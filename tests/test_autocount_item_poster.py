"""The item poster (#546 slice N1): which sheet rows become stock items, and that no item is ever made twice or changed.

Runs the real command line over a SQLite copy of the tables it reads; only the PowerShell bridge is a stand-in (its own tests are
test_autocount_item_poster_bridge_ps.py). Fake data only.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _item_poster_support import GOOD, LENGTHS, NOW, OTHER_USER, RIGHTS, ROOT, SGT, USER, FakeBridge, PosterCase, ap, code, fault, ip, poster, refusal, row, rows, rows_file, settings  # noqa: E402

BOTH_READ = timedelta(minutes=15)
LOGIN_REFUSED = {"error": ap.LOGIN_FAILED_CODE, "step": ap.LOGIN_STEP, "stage": "before_save"}


class RowRules(PosterCase):
    """Which row waits, which is held and why. Every held row leaves AutoCount as it was."""

    def setUp(self):
        super().setUp()
        self.start()

    def assert_held(self, item: dict[str, str], *reasons: str, n: int = 1) -> None:
        self.run_twice(item)
        self.assertEqual(self.status(n), ("HELD", list(reasons)))
        self.assertEqual(self.bridge.saved, [])

    def test_a_good_row_becomes_an_item_after_two_readings(self):
        self.put(row(1))
        self.main("run")
        self.assertEqual(self.status(1), ("WAITING", ["seen_once"]))
        self.assertEqual(self.bridge.saved, [])
        self.later()
        self.put(row(1))
        exit_code, out = self.main("run")
        self.assertEqual((exit_code, out["counts"]), (0, {"CREATED": 1}))
        item, units = self.reader_item(1)
        self.assertEqual({h: str(ip._cell(h, item, units[0])).rstrip("0").rstrip(".") for h in ("Price", "Cost", "ItemGroup")},
                         {"Price": "129.9", "Cost": "61.25", "ItemGroup": "GRP-EX"})

    def reader_item(self, n: int):
        return poster.ItemReader(poster.parse_settings(settings(self.tmp)), connect=lambda _c: self.book).item(code(n))

    def test_the_same_reading_twice_is_not_two_readings(self):
        self.put(row(1))
        self.main("run")
        self.later()
        self.main("run")  # the sheet reader wrote nothing new
        self.assertEqual(self.status(1), ("WAITING", ["seen_once"]))
        self.assertEqual(self.bridge.saved, [])

    def test_a_row_that_changed_between_two_readings_waits_again(self):
        self.put(row(1))
        self.main("run")
        self.later()
        self.run_twice(row(1, Price="139.9"))
        self.assertEqual(self.bridge.saved, [code(1)])
        created = next(e for e in self.audit() if e["event"] == "create_intent")
        self.assertEqual(created["fields"]["Price"], "139.9")
        self.assertEqual(datetime.fromisoformat(created["at"]), NOW + 3 * BOTH_READ)  # not at the second reading, which was the changed row's first

    def test_a_row_that_only_moved_in_the_sheet_does_not_wait_again(self):
        self.put(row(1))
        self.main("run")
        self.later()
        self.put(row(2), row(1))
        self.main("run")
        self.assertEqual(self.bridge.saved, [code(1)])

    def test_a_half_typed_row_waits_and_is_held_only_after_a_day(self):
        half = row(1, Price="", ItemGroup="NO-SUCH", ItemBrand="")
        self.run_twice(half)
        self.assertEqual(self.status(1), ("WAITING", ["empty:ItemBrand", "empty:Price"]))
        self.assertEqual(self.events(), [])
        self.later(23 * 60)
        self.put(row(1, Price="", ItemGroup="NO-SUCH"))  # still typing: the day counts from the first gap
        self.main("run")
        self.assertEqual(self.status(1)[0], "WAITING")
        self.later(60)
        self.put(row(1, Price="", ItemGroup="NO-SUCH"))
        self.main("run")
        self.assertEqual(self.status(1), ("HELD", ["empty:Price", "unknown:ItemGroup"]))
        self.assertEqual(self.bridge.saved, [])

    def test_a_sheet_error_waits_like_a_gap(self):
        for text in ("#REF!", "#N/A", "Loading..."):
            with self.subTest(text):
                self.run_twice(row(1, ItemCategory=text))
                self.assertEqual(self.status(1), ("WAITING", ["sheet_error:ItemCategory"]))
        self.assertEqual(self.bridge.saved, [])

    def test_a_duplicate_holds_every_copy(self):
        for name, other in (("the same", code(1)), ("capitals", "ab-1"), ("zeros in front", "00" + code(1))):
            with self.subTest(name):
                first = row(1) if name != "capitals" else {**row(1), "ItemCode": "AB-1"}
                self.run_twice(first, {**row(1), "ItemCode": other}, row(2))
                held = [r for r in self.result()["rows"] if r["status"] == "HELD"]
                self.assertEqual([r["reasons"] for r in held], [["duplicate_in_sheet"]] * 2)
        self.assertEqual(self.bridge.saved, [code(2)])

    def test_a_clash_with_another_items_barcode_or_near_code_is_held(self):
        self.book.add(row(50), BarCode=code(1))
        self.book.add({**row(51), "ItemCode": "0" + code(2)})
        self.run_twice(row(1), row(2))
        self.assertEqual([self.status(1), self.status(2)], [("HELD", ["barcode_clash"])] * 2)
        self.assertEqual(self.bridge.saved, [])

    def test_a_blank_inside_a_code_makes_no_new_code(self):
        self.book.add(row(1))
        self.run_twice({**row(1), "ItemCode": code(1)[:7] + " " + code(1)[7:]}, {**row(2), "ItemCode": "AB 1"}, {**row(3), "ItemCode": "AB1"})
        self.assertEqual([(r["status"], r["reasons"]) for r in self.result()["rows"]],
                         [("HELD", ["code_has_blanks", "barcode_clash"]), ("HELD", ["duplicate_in_sheet", "code_has_blanks"]), ("HELD", ["duplicate_in_sheet"])])
        self.assertEqual(self.bridge.saved, [])

    def test_a_zero_price_or_cost_is_held_also_without_stock_control(self):
        self.assert_held(row(1, Price="0", Cost="0.00", StockControl="F"), "zero:Price", "zero:Cost")

    def test_numbers_must_be_plain(self):
        for text in ("1,299.00", "$12", "-5", "1e3", "12.123456789", "abc"):
            with self.subTest(text):
                self.assert_held(row(1, Price=text), "not_a_number:Price")

    def test_the_cost_goes_in_with_two_decimals_rounded_half_up(self):
        """Row 134: as the bulk import does. Exact decimals: 1.005 and 2.675 are a little less as floating point numbers."""
        cases = {"1.005": "1.01", "2.675": "2.68", "61.245": "61.25", "61.2449": "61.24", "61.24999999": "61.25", "0.005": "0.01", "99.995": "100", "100": "100",
                 "61.2": "61.2", "61.25": "61.25", "61.20000000": "61.2", "999999999.99499999": "999999999.99"}
        self.run_twice(*(row(n, Cost=text) for n, text in enumerate(cases, start=1)))
        self.assertEqual(self.result()["counts"], {"CREATED": len(cases)})
        sent = [e["fields"]["Cost"] for e in self.audit() if e["event"] == "create_intent"]
        self.assertEqual(sent, [wanted if text != "61.20000000" else text for text, wanted in cases.items()])
        held = {r["item_code"]: f for r in self.result()["rows"] for f in r["fields"] if f["field"] == "Cost"}
        self.assertEqual([held[code(n)]["autocount"] for n in range(1, len(cases) + 1)], list(cases.values()))

    def test_a_cost_that_rounds_to_nothing_is_held_and_a_price_is_never_rounded(self):
        self.assert_held(row(1, Cost="0.004"), "zero:Cost")
        self.run_twice(row(2, Price="129.995"))
        self.assertEqual([e["fields"]["Price"] for e in self.audit() if e["event"] == "create_intent"], ["129.995"])

    def test_a_third_decimal_of_the_cost_is_never_a_difference(self):
        """Whichever side has it: some items hold more than two decimals in AutoCount. A cent is a difference."""
        cases = (("61.245", "61.25", None), ("61.25", "61.245", None), ("61.245", "61.245", None), ("61.245", "61.24", "61.25"), ("61.25", "61.244", "61.25"))
        for n, (_sheet, holds, _differs) in enumerate(cases, start=1):
            self.book.add(row(n), Cost=holds)
        self.run_twice(*(row(n, Cost=sheet) for n, (sheet, _holds, _differs) in enumerate(cases, start=1)))
        self.assertEqual([self.status(n) for n in range(1, 6)], [("EXISTS", ["already_there"])] * 3 + [("DIFFERS", ["differs:Cost"])] * 2)
        self.assertEqual([self.line(n)["fields"][0]["sheet"] for n in (4, 5)], ["61.25"] * 2)

    def test_a_rate_other_than_1_is_held(self):
        self.assert_held(row(1, Rate="12"), "rate_not_1")

    def test_codes_autocount_does_not_know_are_held(self):
        for heading in (*ip.MASTERS, "UOM"):
            with self.subTest(heading):
                self.assert_held(row(1, **{heading: "NEW-ONE"}), "unknown:" + heading)

    def test_a_text_that_is_too_long_is_held_and_never_cut(self):
        self.assert_held(row(1, Description="D" * 101), "too_long:Description")
        self.run_twice(row(2, Description="D" * 100))
        self.assertEqual(self.status(2)[0], "CREATED")
        self.run_twice(row(3, Description="D" * 99 + "\U0001f600"))  # the database counts this one as two
        self.assertEqual(self.status(3), ("HELD", ["too_long:Description"]))

    def test_the_length_comes_from_autocounts_own_columns(self):
        self.book.conn.execute("UPDATE INFORMATION_SCHEMA.COLUMNS SET CHARACTER_MAXIMUM_LENGTH = 20 WHERE COLUMN_NAME = 'Description'")
        self.assertGreater(LENGTHS["Description"], len(GOOD["Description"]))
        self.assert_held(row(1), "too_long:Description")

    def test_codes_that_are_not_codes_are_held(self):
        for text, reason in ((code(1)[:7] + " " + code(1)[7:], "code_has_blanks"), ("AB 1", "code_has_blanks"), ("2.0E+12", "code_is_a_rounded_number"),
                             ("AB\u00e91", "code_characters"), ("AB1\u00a0", "code_characters"), ("9" * 31, "code_characters")):
            with self.subTest(text):
                self.run_twice({**row(1), "ItemCode": text})
                self.assertEqual([(r["status"], r["reasons"]) for r in self.result()["rows"]], [("HELD", [reason])])
        self.assertEqual(self.bridge.saved, [])

    def test_blanks_around_a_code_are_cut_off(self):
        """Row 135: AutoCount has such codes without the blank."""
        self.run_twice(*({**row(n), "ItemCode": text} for n, text in ((1, code(1) + " "), (2, "  " + code(2)), (3, " " + code(3) + "  "))))
        self.assertEqual([self.status(n) for n in (1, 2, 3)], [("CREATED", [])] * 3)
        self.assertEqual((sorted(self.bridge.saved), sorted(self.book.codes())), ([code(1), code(2), code(3)],) * 2)
        self.assertEqual([r["item_code"] for r in self.result()["rows"]], [code(1), code(2), code(3)])

    def test_every_check_on_doubles_sees_the_code_without_the_blanks(self):
        for spelled in (" {}", "{} ", " {} "):
            with self.subTest(spelled):
                self.setUp()
                self.start({**row(5), "ItemCode": code(5) + " "})
                self.book.add(row(3))
                self.book.add(row(50), BarCode=code(4))
                typed = {n: {**row(n), "ItemCode": spelled.format(code(n))} for n in (1, 2, 3, 4, 5)}
                self.run_twice(row(1), typed[1], {**typed[2], "ItemCode": spelled.format(code(2)[:-1] + "0")}, typed[3], typed[4], typed[5])
                found = [(r["item_code"], r["status"], r["reasons"]) for r in self.result()["rows"]]
                self.assertEqual(found, [(code(1), "HELD", ["duplicate_in_sheet"])] * 2 + [(code(2)[:-1] + "0", "HELD", ["wrong_check_digit"]), (code(3), "EXISTS", ["already_there"]),
                                         (code(4), "HELD", ["barcode_clash"]), (code(5), "OLDER_ROW", ["older_row"])])
                self.assertEqual(self.bridge.saved, [])

    def test_the_sheets_other_lines_lose_the_blanks_of_their_code_too(self):
        """So the line of an item that AutoCount has still stands for it, and no second one goes in."""
        self.book.add(row(1))
        self.known = ({**row(1), "ItemCode": " " + code(1) + " "},)
        self.run_twice({**row(2), "Desc2": row(1)["Desc2"]})
        self.assertEqual(self.status(2), ("HELD", ["same_item:" + code(1)]))
        self.assertIn("in row 500 of the sheet", self.line(2)["message"])

    def test_a_new_line_with_the_code_of_one_of_the_sheets_other_lines_is_held(self):
        """Row 139. The sheet reader takes a code with a blank in front for a new one; its twin is in AutoCount's hourly list."""
        line = {**row(2), "ItemCode": " " + code(1)}
        for deleted in (True, False):  # since that list was read
            with self.subTest(deleted=deleted):
                self.setUp()
                self.known = (row(1),)
                self.start()
                if not deleted:
                    self.book.add(row(1))
                self.put(line)
                self.main("run")
                self.assertEqual(self.events("held"), [])
                for _ in range(3):
                    self.later()
                    self.put(line)
                    self.main("run")
                self.assertEqual((self.line(1)["status"], self.line(1)["reasons"]), ("HELD", ["duplicate_in_sheet"]))
                self.assertEqual((self.line(1)["message"], len(self.events("held"))), ("The same item code is in row 500 of the sheet too.", 1))
                self.assertEqual(self.bridge.saved, [])

    def test_a_line_whose_code_only_looks_like_another_ones_stays_quiet_while_autocount_has_both(self):
        """Zeros in front make another code, so these are two items."""
        self.book.add(row(1))
        self.book.add({**row(2), "ItemCode": "0" + code(1)})
        self.known = ({**row(2), "ItemCode": "0" + code(1)},)
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("EXISTS", ["already_there"]))

    def test_a_hidden_character_is_held_and_blanks_around_a_text_are_dropped(self):
        self.assert_held(row(1, Desc2="Example\nJacket", UDF_StockSize="L\u200b"), "hidden_character:Desc2", "hidden_character:UDF_StockSize")
        self.run_twice(row(2, Description="  Caf\u00e9 Jacket  "))
        self.assertEqual(self.status(2)[0], "CREATED")
        intent = [e for e in self.audit() if e["event"] == "create_intent"][-1]
        self.assertEqual(intent["fields"]["Description"], "Caf\u00e9 Jacket")

    def test_flags_are_t_or_f(self):
        self.assert_held(row(1, StockControl="Yes", UDF_UOM_AutoSync="t"), "not_t_or_f:StockControl", "not_t_or_f:UDF_UOM_AutoSync")

    def test_only_the_named_fields_may_be_empty(self):
        self.over = {"may_be_empty": ["UDF_StockGender"]}
        self.run_twice(row(1, UDF_StockGender=""), row(2, UDF_StockColour=""))
        self.assertEqual((self.status(1)[0], self.status(2)), ("CREATED", ("WAITING", ["empty:UDF_StockColour"])))

    def test_autocounts_own_spelling_of_a_known_code_is_sent(self):
        self.run_twice(row(1, ItemGroup="grp-ex"))
        self.assertEqual(self.status(1)[0], "CREATED")
        self.assertEqual([e["fields"]["ItemGroup"] for e in self.audit() if e["event"] == "create_intent"], ["GRP-EX"])

    def test_every_reason_and_status_has_its_sentence(self):
        for reason in rows.REASONS:
            self.assertNotIn("{", rows.message(reason + ":Price"))
        source = "".join((ROOT / "autocount-item-poster" / name).read_text(encoding="utf-8") for name in ("xb_item_poster.py", "xb_item_rows.py"))
        used = set(re.findall(r'\["([a-z_0-9]+):?"\]|\["([a-z_0-9]+):" \+|\["([a-z_0-9]+)"', source))
        self.assertGreater(len(used), 10)


class CheckDigit(PosterCase):
    """A barcode whose last digit does not fit is a typing mistake. Only what can be a barcode is judged."""

    def setUp(self):
        super().setUp()
        self.start()

    def held_for(self, item_code: str) -> list[str]:
        self.run_twice({**row(1), "ItemCode": item_code})
        (line,) = self.result()["rows"]
        return line["reasons"] if line["status"] == "HELD" else [line["status"]]

    def test_one_digit_typed_wrong_is_held_whichever_it_is(self):
        good = code(1)
        for place in range(len(good)):
            with self.subTest(place):
                wrong = good[:place] + str((int(good[place]) + 1) % 10) + good[place + 1:]
                self.assertEqual(self.held_for(wrong), ["wrong_check_digit"])
        self.assertEqual(self.bridge.saved, [])
        self.assertEqual(self.held_for(good), ["CREATED"])

    def test_the_barcode_lengths_are_judged(self):
        for good in ("200000000004", "2000000000015", "20000000000011"):
            with self.subTest(good):
                self.assertEqual(self.held_for(good[:-1] + str((int(good[-1]) + 1) % 10)), ["wrong_check_digit"])

    def test_a_code_that_is_no_barcode_is_not_judged(self):
        for n, item_code in enumerate(("AB-1", "20000000000A1", "12345678", "20000000001", "200000000000011", "2000000-000001")):
            with self.subTest(item_code):
                self.assertEqual(self.held_for_new(n, item_code), "CREATED")

    def held_for_new(self, n: int, item_code: str) -> str:
        self.run_twice({**row(50 + n), "ItemCode": item_code})
        return self.result()["rows"][0]["status"]

    def test_an_item_autocount_has_is_not_judged_so_adding_it_by_hand_settles_it(self):
        wrong = "2000000000016"
        self.assertEqual(self.held_for(wrong), ["wrong_check_digit"])
        self.assertIn("last digit", self.events("held")[0]["message"])
        self.book.add({**row(1), "ItemCode": wrong})
        self.assertEqual(self.held_for(wrong), ["EXISTS"])
        self.assertEqual(len(self.events("held")), 1)


class SameItem(PosterCase):
    """A new line that is an existing item under another code is held, and the other code is named (row 108, INT-AUT117-073)."""

    def setUp(self):
        super().setUp()
        self.start()

    def like(self, n: int, other: int, **over: str) -> dict[str, str]:
        """The line of item `other` under code n."""
        return row(other, ItemCode=code(n), **over)

    def read(self, *items, known=()) -> None:
        """One reading of the sheet and one run."""
        self.known = known
        self.later()
        self.put(*items)
        self.main("run")

    def twice(self, *items, known=()) -> None:
        self.read(*items, known=known)
        self.read(*items, known=known)

    def assert_same(self, n: int, *others: int) -> str:
        """Held for the others. The reason has another name exactly when the sentence says that it is not certain (row 120)."""
        message = self.line(n)["message"]
        self.assertEqual(self.status(n), ("HELD", [("not_certain:" if "ot certain" in message else "same_item:") + code(o) for o in others]))
        self.assertNotIn(code(n), self.bridge.saved)
        return message

    def test_an_item_autocount_has_under_another_code_is_held_with_its_stock(self):
        self.book.add(row(1))
        self.book.stock(code(1), 3, 2, -1)
        self.twice(self.like(2, 1))
        self.assertEqual(self.assert_same(2, 1), f"AutoCount has this item as {code(1)}, 4 in stock. Not certain if its code was changed.")
        self.assertEqual(self.events("held")[0]["message"], self.line(2)["message"])

    def test_capitals_and_blanks_make_no_other_item_and_price_and_text_do_not_count(self):
        self.book.add(row(1, ItemBrand="Brand-Ex", UDF_StockSize="l", UDF_StockColour="dark  blue", Description="Another text", Price="5"))
        self.twice(self.like(2, 1, Desc2="EXAMPLE JACKET  1", UDF_StockColour="Dark Blue"))
        self.assert_same(2, 1)

    def test_any_of_the_six_that_differs_makes_another_item(self):
        self.book.add(row(1))
        self.book.conn.execute("INSERT INTO ItemBrand (ItemBrand) VALUES ('BRAND-2')")
        self.book.conn.execute("INSERT INTO ItemClass (ItemClass) VALUES ('CLASS-2')")
        cases = {"ItemBrand": "BRAND-2", "ItemClass": "CLASS-2", "Desc2": "Other Jacket", "UDF_StockSize": "XL", "UDF_StockColour": "Red", "UDF_StockGender": "W"}
        self.twice(*(self.like(10 + n, 1, **{heading: value}) for n, (heading, value) in enumerate(cases.items())))
        for n, heading in enumerate(cases):
            with self.subTest(heading):
                self.assertEqual(self.status(10 + n)[0], "CREATED")

    def test_a_line_without_size_or_colour_is_the_same_item_only_with_the_same_description(self):
        """Row 111: with DEFAULT on both lines the whole description decides."""
        self.over = {"may_be_empty": ["UDF_StockSize", "UDF_StockColour"]}
        for n, (heading, value) in enumerate((h, v) for h in ("UDF_StockSize", "UDF_StockColour") for v in ("", "DEFAULT", "Default ")):
            with self.subTest(heading, value=value):
                old = row(20 + n, **{heading: value.strip()})
                self.book.add(old)
                same, other = self.like(30 + n, 20 + n, **{heading: value}), self.like(40 + n, 20 + n, **{heading: value, "Description": "EX_1234_Example Jacket_Long"})
                self.twice(same, other, known=[old])
                self.assertIn("in row 500", self.assert_same(30 + n, 20 + n))
                self.assertEqual(self.status(40 + n)[0], "CREATED")

    def test_a_line_without_a_size_is_held_also_when_only_autocount_has_the_item(self):
        self.book.add(row(1, UDF_StockSize="DEFAULT"))
        self.twice(self.like(2, 1, UDF_StockSize="DEFAULT"))
        self.assertIn("AutoCount has this item as " + code(1), self.assert_same(2, 1))

    def test_two_new_lines_for_one_item_hold_each_other(self):
        self.twice(row(1), self.like(2, 1), row(3))
        self.assertEqual(self.assert_same(1, 2), f"Same item as {code(2)} in row 101 of the sheet, which AutoCount lacks too.")
        self.assertEqual(self.assert_same(2, 1), f"Same item as {code(1)} in row 100 of the sheet, which AutoCount lacks too.")
        self.assertEqual(self.bridge.saved, [code(3)])
        self.twice(self.like(2, 1))  # one of them is deleted: the other goes in
        self.assertEqual(self.status(2)[0], "CREATED")

    def test_another_line_of_the_sheet_is_named_with_its_row_and_stock(self):
        self.book.add(row(1))
        self.book.stock(code(1), 7)
        self.twice(self.like(2, 1), known=[row(9), row(1)])
        self.assertEqual(self.assert_same(2, 1), f"Same item as {code(1)} in row 501 of the sheet, 7 in stock.")

    def test_the_sheets_own_words_count_also_where_autocount_holds_others(self):
        self.book.add(row(1, UDF_StockColour="Navy"))
        self.twice(self.like(2, 1), known=[row(1)])
        self.assertIn("in row 500", self.assert_same(2, 1))

    def test_full_width_letters_make_no_other_item(self):
        self.book.add(row(1))
        self.twice(self.like(2, 1, UDF_StockColour="\uff22\uff4c\uff55\uff45"))  # Blue, as some keyboards type it
        self.assert_same(2, 1)

    def test_every_other_code_is_named_once(self):
        self.book.add(row(1))
        self.book.add(self.like(3, 1))
        self.twice(self.like(2, 1), known=[self.like(3, 1)])
        self.assertEqual(sorted(self.status(2)[1]), sorted("same_item:" + code(n) for n in (1, 3)))

    def test_items_that_share_a_description_already_are_never_held_or_told(self):
        """193 such groups are on the real sheet and in AutoCount."""
        for n in (1, 2, 3):
            self.book.add(self.like(n, 1))
        self.twice(self.like(3, 1), known=[self.like(1, 1), self.like(2, 1)])  # 3 is still in the file: AutoCount's list is an hour old
        self.assertEqual((self.status(3), self.events()), (("EXISTS", ["already_there"]), []))

    def test_an_older_row_is_not_judged(self):
        self.book.add(row(1))
        self.put(self.like(2, 1))
        self.main("older-rows", "--write")
        self.twice(self.like(2, 1))
        self.assertEqual((self.status(2), self.events()), (("OLDER_ROW", ["older_row"]), []))

    def test_an_inactive_item_under_another_code_counts_and_is_called_inactive(self):
        self.book.add(row(1), IsActive="F")
        self.twice(self.like(2, 1))
        self.assertIn(f"as {code(1)} (inactive), 0 in stock.", self.assert_same(2, 1))

    def test_an_inactive_item_with_the_lines_own_code_is_neither_made_nor_switched_on(self):
        self.book.add(row(1), IsActive="F")
        self.book.add(row(2, Price="5"), IsActive="F")
        self.twice(row(1), row(2))  # the reader sends them: its list may lack inactive items
        self.assertEqual((self.status(1), self.status(2)), (("EXISTS", ["already_there"]), ("DIFFERS", ["differs:Price"])))
        self.assertEqual((self.events(), self.bridge.saved), ([], []))
        self.assertEqual(self.book.conn.execute("SELECT DISTINCT IsActive FROM Item").fetchall(), [("F",)])

    # a code that was changed on the sheet: the new item is made ------------

    def assert_changed(self, n: int, other: int, stock: int = 0) -> None:
        """The new code became an item, and the email's line names the old one."""
        self.assertEqual(self.status(n), ("CREATED", ["code_changed:" + code(other)]))
        (event,) = [e for e in self.events("created") if e["item_code"] == code(n)]
        self.assertEqual(event["message"], f"The sheet had this item as {code(other)} before. AutoCount still has {stock} in stock under it.")
        self.assertEqual((self.line(n)["message"], self.events("held")), (event["message"], []))

    def test_a_changed_code_is_made_and_names_the_old_one_with_its_stock(self):
        self.book.add(row(1))
        self.book.stock(code(1), 5)
        self.read(known=[row(8), row(1), row(9)])
        self.twice(self.like(2, 1), known=[row(8), row(9)])
        self.assert_changed(2, 1, 5)
        self.book.stock(code(1), 4)
        self.twice(self.like(2, 1), known=[row(8), row(9)])
        self.assert_changed(2, 1, 5)  # told as it was, and once

    def test_a_dry_run_names_the_old_code_too(self):
        self.over = {"dry_run": True}
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.twice(self.like(2, 1))
        self.assertEqual(self.status(2), ("WOULD_CREATE", ["code_changed:" + code(1)]))

    def test_a_changed_code_that_is_no_barcode_or_belongs_to_an_inactive_item_is_made_too(self):
        self.book.add(row(1), IsActive="F")
        self.read(known=[row(1)])
        self.twice({**row(1), "ItemCode": "AB-1"})
        self.assertEqual((self.bridge.saved, self.result()["rows"][0]["reasons"]), (["AB-1"], ["code_changed:" + code(1)]))

    def test_a_changed_code_with_a_wrong_check_digit_is_held_and_names_the_old_one(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        wrong = {**row(1), "ItemCode": "2000000000023"}
        self.twice(wrong)
        (line,) = self.result()["rows"]
        self.assertEqual((line["status"], line["reasons"]), ("HELD", ["wrong_check_digit"]))
        self.assertIn(f"had this item as {code(1)} before", line["message"])
        self.twice(self.like(2, 1))  # corrected
        self.assertEqual(self.status(2), ("CREATED", ["code_changed:" + code(1)]))

    def test_a_changed_code_of_an_incomplete_line_is_seen_too(self):
        for size in ("DEFAULT", ""):
            with self.subTest(size):
                self.setUp()
                self.over = {"may_be_empty": ["UDF_StockSize"]}
                self.book.add(row(1, UDF_StockSize=size))
                self.read(known=[row(1, UDF_StockSize=size)])
                self.twice(self.like(2, 1, UDF_StockSize=size))
                self.assert_changed(2, 1)

    def test_a_code_deleted_first_and_typed_later_is_a_changed_code(self):
        self.book.add(row(1))
        self.read(known=[row(1), row(9)])
        for _ in range(3):
            self.read(known=[row(9)])  # the cell stands empty: a line without a code is not in the file
        self.twice(self.like(2, 1), known=[row(9)])
        self.assert_changed(2, 1)

    def test_many_codes_changed_at_once_are_all_made(self):
        old = [row(n) for n in range(1, 19)]
        for item in old:
            self.book.add(item)
        self.read(known=old)
        self.twice(*(self.like(100 + n, n) for n in range(18, 0, -1)))  # and the sheet was sorted the other way
        for n in range(1, 19):
            self.assert_changed(100 + n, n)

    def test_a_code_changed_twice_names_the_last_one(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.twice(self.like(2, 1))
        self.read(known=[self.like(2, 1)])
        self.twice(self.like(3, 1))
        self.assertEqual(self.status(3), ("CREATED", ["code_changed:" + code(2)]))

    def test_a_separate_line_after_a_changed_code_is_held(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.twice(self.like(2, 1))
        self.twice(self.like(3, 1), known=[self.like(2, 1)])
        self.assertEqual(self.status(3), ("HELD", ["same_item:" + code(2), "same_item:" + code(1)]))
        self.assertIn(f"Same item as {code(2)} in row 500", self.line(3)["message"])

    def test_two_lines_that_could_be_the_changed_one_are_both_held(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.twice(self.like(2, 1), self.like(3, 1))
        self.assertEqual((self.status(2)[0], self.status(3)[0], self.bridge.saved), ("HELD", "HELD", []))
        self.assertIn("same_item:" + code(1), self.status(2)[1])

    def test_two_lines_made_into_one_with_a_new_code_name_both_old_codes(self):
        """Both went in one reading, so nobody can say which of the two lines it was. The item is the same, and it has one line now."""
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        self.book.stock(code(2), 6)
        self.read(known=[row(1), self.like(2, 1)])
        self.twice(self.like(3, 1))
        self.assertEqual(self.status(3), ("CREATED", ["code_changed:" + code(2), "code_changed:" + code(1)]))
        self.assertEqual(self.line(3)["message"], f"The sheet had this item as {code(2)} (6 in stock) and {code(1)} (0 in stock) before.")

    def test_of_many_old_codes_those_with_stock_are_named_and_the_rest_is_counted(self):
        old = [row(1), *(self.like(n, 1) for n in (2, 3, 4))]
        for item in old:
            self.book.add(item)
        self.book.stock(code(3), 6)
        self.read(known=old)
        self.twice(self.like(5, 1))
        message = self.line(5)["message"]
        self.assertEqual(message, f"The sheet had this item as {code(3)} (6 in stock), {code(1)} (0 in stock) and 2 more before.")
        self.assertLessEqual(len(message), poster.EMAIL_SHOWS)
        self.assertEqual(len(self.status(5)[1]), 4)  # the results file has them all

    def test_a_wrong_digit_and_two_old_codes_are_one_short_text(self):
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        self.read(known=[row(1), self.like(2, 1)])
        self.twice(row(1, ItemCode="2000000000000"))
        message = self.result()["rows"][0]["message"]
        self.assertEqual(message, f"A digit is wrong. The sheet had this item as {code(1)} and {code(2)} before.")
        self.assertLessEqual(len(message), poster.EMAIL_SHOWS)

    def test_a_line_that_autocount_has_as_this_item_stands_whatever_its_words_say(self):
        """Row 118: the line of code 2 spells its colour in another way than AutoCount has it. Code 1 went, and code 4 is typed."""
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        for words in ({"UDF_StockColour": "Blau"}, {"UDF_StockSize": ""}):
            with self.subTest(words):
                other = self.like(2, 1, **words)
                self.read(known=[row(1), other])
                self.twice(self.like(4, 1), known=[other])
                self.assertIn("in row 500 of the sheet", self.assert_same(4, 2, 1))
        self.twice(self.like(4, 1))  # the other line goes, too
        self.assertEqual(self.status(4)[0], "CREATED")

    def test_default_and_an_empty_field_are_the_same(self):
        """Row 119."""
        for n, heading in enumerate(("UDF_StockSize", "UDF_StockColour")):
            for m, (held, typed) in enumerate((("", "DEFAULT"), ("DEFAULT", ""), ("Default", "DEFAULT"))):
                with self.subTest(heading=heading, held=held):
                    old, new = 10 * n + m + 1, 10 * n + m + 51
                    self.book.add(row(old, **{heading: held}))
                    self.over = {"may_be_empty": [heading]}
                    self.twice(self.like(new, old, **{heading: typed}))
                    self.assert_same(new, old)

    def test_a_line_that_stays_held_for_another_reason_is_told_again(self):
        """Row 120: the person deletes the old line, and with it more than ten others, so nobody can say that the code was changed."""
        old = [row(n) for n in range(1, 13)]
        for item in old:
            self.book.add(item)
        self.read(known=old)
        self.twice(self.like(40, 1), known=old)
        self.assertIn("in row 500", self.assert_same(40, 1))
        self.twice(self.like(40, 1))
        self.assertIn("That is not certain.", self.assert_same(40, 1))
        self.assertEqual([e["reasons"] for e in self.events("held")], [["same_item:" + code(1)], ["not_certain:" + code(1)]])
        self.twice(self.like(40, 1))
        self.assertEqual(len(self.events("held")), 2)

    def test_a_sheet_that_lost_rows_makes_no_changed_code(self):
        """A second line for an item comes while most of the sheet is missing: nobody can say that its line was the old one."""
        old = [row(n) for n in range(1, 31)]
        for item in old:
            self.book.add(item)
        self.read(known=old)
        self.twice(self.like(40, 30), known=old[:3])
        self.assertEqual(self.assert_same(40, 30), f"This line may have had the code {code(30)} before, 0 in stock. That is not certain.")
        self.twice(self.like(40, 30), known=old)
        self.assertIn("in row 529", self.assert_same(40, 30))
        self.assertEqual((self.bridge.saved, len(self.events("held"))), ([], 2))  # each reason once

    def test_ten_other_lost_rows_are_still_certain_and_eleven_are_not(self):
        for lost, status in ((10, "CREATED"), (11, "HELD")):
            with self.subTest(lost):
                self.setUp()
                old = [row(n) for n in range(1, lost + 2)]
                for item in old:
                    self.book.add(item)
                self.read(known=old)
                self.twice(self.like(40, 1))
                self.assertEqual(self.status(40)[0], status)

    def test_many_codes_changed_while_their_cells_still_load_are_no_lost_rows(self):
        old = [row(n) for n in range(1, 16)]
        for item in old:
            self.book.add(item)
        self.read(known=old)
        self.read(*(self.like(100 + n, n, Desc2="Loading...") for n in range(1, 16)))
        self.twice(*(self.like(100 + n, n) for n in range(1, 16)))
        for n in range(1, 16):
            self.assert_changed(100 + n, n)

    def test_a_sorted_or_shortened_sheet_has_no_changed_codes(self):
        lines = [row(n) for n in range(1, 6)]
        for item in lines:
            self.book.add(item)
        new = row(20, ItemGroup="NO-SUCH")  # stays on the sheet, held for another reason
        self.twice(new, known=lines)
        for known in (lines[::-1], lines[2:], lines[:1], lines, []):
            self.twice(new, known=known)
            self.assertEqual(self.status(20), ("HELD", ["unknown:ItemGroup"]))
        self.assertEqual(len(self.events("held")), 1)

    def test_a_line_missing_in_one_reading_lets_no_second_line_in(self):
        """Somebody cuts a row to move it, and the sheet is read before it is pasted."""
        self.book.add(row(1))
        self.read(known=[row(1)])
        for lines in ([row(1)], [row(1)], [], [row(1)]):
            self.read(self.like(2, 1), known=lines)
            self.assertEqual(self.bridge.saved, [])
        self.assert_same(2, 1)
        self.assertEqual(len(self.events("held")), 1)

    def test_a_mistyped_code_that_was_no_item_is_no_old_code(self):
        self.twice(row(1, ItemCode="2000000000016"))
        self.assertEqual(self.result()["rows"][0]["reasons"], ["wrong_check_digit"])
        self.twice(row(1))
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_an_old_code_that_autocount_has_no_more_is_not_named(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.book.drop_item(code(1))
        self.twice(self.like(2, 1))
        self.assertEqual(self.status(2), ("CREATED", []))

    def test_the_old_code_is_told_also_after_a_stop_right_after_the_save(self):
        self.book.add(row(1))
        self.read(known=[row(1)])

        def on(fields):
            self.bridge.save(fields)
            raise ap.BridgeOutcomeUnknown("bridge_output_unreadable")

        self.bridge.on = on
        self.twice(self.like(2, 1))
        self.read()
        (event,) = self.events("created")
        self.assertIn(f"had this item as {code(1)} before", event["message"])

    def test_a_line_that_a_person_makes_different_goes_in(self):
        self.book.add(row(1))
        self.twice(self.like(2, 1))
        self.assert_same(2, 1)
        self.twice(self.like(2, 1, UDF_StockColour="Blue 2027"))
        self.assertEqual(self.status(2)[0], "CREATED")

    def test_an_item_added_by_hand_ends_it(self):
        self.book.add(row(1))
        self.twice(self.like(2, 1))
        self.assert_same(2, 1)
        self.book.add(self.like(2, 1))
        self.twice(self.like(2, 1))
        self.assertEqual((self.status(2)[0], len(self.events("held"))), ("EXISTS", 1))

    def test_it_is_told_once_whatever_the_stock_and_the_rows_do(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.twice(self.like(2, 1), known=[row(1)])
        for lines in ([row(9), row(1)], [row(1)]):  # moved, and back
            self.book.stock(code(1), 1)
            self.twice(self.like(2, 1), known=lines)
            self.assert_same(2, 1)
        self.assertEqual(len(self.events("held")), 1)
        self.book.add(self.like(3, 1))  # one more code for it is something new
        self.twice(self.like(2, 1), known=[row(1)])
        self.assertEqual(len(self.events("held")), 2)

    # one line for an item, or two (rows 110, 112 and 113; from the review g2-546-7) ------------

    def test_a_second_line_is_held_while_another_line_of_the_item_stands(self):
        """Item 1 has two codes and two lines. One line is taken off, and later somebody types a line with a third code."""
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        self.read(known=[row(1), self.like(2, 1)])
        self.twice(known=[self.like(2, 1)])
        self.twice(self.like(4, 1), known=[self.like(2, 1)])
        self.assertEqual(self.status(4), ("HELD", ["same_item:" + code(2), "same_item:" + code(1)]))
        self.assertEqual(self.line(4)["message"], f"Same item as {code(2)} in row 500 of the sheet, 0 in stock. AutoCount has this item as {code(1)}, 0 in stock.")
        self.assertEqual(self.bridge.saved, [])

    def test_a_changed_code_is_held_while_a_second_line_of_the_item_stands(self):
        """One line for an item (INT-AUT546-20): two are named, not guessed away. With the second line off, the code goes in."""
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        self.read(known=[row(1), self.like(2, 1)])
        self.twice(self.like(4, 1), known=[self.like(2, 1)])
        self.assertIn(f"Same item as {code(2)} in row 500", self.assert_same(4, 2, 1))
        self.twice(self.like(4, 1))
        self.assertEqual(self.status(4), ("CREATED", ["code_changed:" + code(2)]))

    def test_another_line_whose_cells_still_load_stands_too(self):
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        self.read(known=[row(1), self.like(2, 1)])
        self.twice(self.like(4, 1), known=[self.like(2, 1, Desc2="Loading...")])
        self.assert_same(4, 2, 1)

    def test_a_code_written_over_the_old_one_goes_in_also_after_it_stood_on_a_second_line(self):
        self.book.add(row(1))
        self.book.stock(code(1), 5)
        self.read(known=[row(1)])
        self.twice(self.like(3, 1), known=[row(1)])  # held, and the email says what to do
        self.assert_same(3, 1)
        self.twice(self.like(3, 1))
        self.assertEqual(self.status(3), ("CREATED", ["code_changed:" + code(1)]))
        self.assertIn("still has 5 in stock", self.line(3)["message"])
        self.assertEqual((len(self.events("held")), len(self.events("created"))), (1, 1))

    def test_a_changed_code_goes_in_also_when_another_code_of_the_item_was_taken_off_earlier(self):
        for item in (row(1), self.like(2, 1)):
            self.book.add(item)
        self.read(known=[row(1), self.like(2, 1)])
        self.twice(known=[row(1)])
        self.twice(self.like(3, 1))
        self.assert_changed(3, 1)

    def test_a_changed_code_goes_in_also_when_a_cell_still_loads_in_the_first_reading(self):
        for text in ("Loading...", "#REF!"):
            with self.subTest(text):
                self.setUp()
                self.book.add(row(1))
                self.read(known=[row(1)])
                self.read(self.like(3, 1, Desc2=text))
                self.twice(self.like(3, 1))
                self.assertEqual(self.status(3), ("CREATED", ["code_changed:" + code(1)]))

    def test_changed_and_back_and_changed_names_the_code_that_the_line_had_last(self):
        self.book.add(row(1))
        self.book.stock(code(1), 5)
        self.read(known=[row(1)])
        self.twice(self.like(2, 1))
        self.twice(known=[row(1)])
        self.twice(self.like(3, 1))
        self.assert_changed(3, 1, 5)

    def test_a_file_that_is_refused_as_older_changes_nothing_that_is_remembered(self):
        """Row 114."""
        self.book.add(row(1))
        self.read(known=[row(1)])
        self.read(known=[row(1)])
        state = self.tmp / "state" / "state.json"
        before = json.loads(state.read_text(encoding="utf-8"))["sheet"]
        self.known = ()
        self.put(row(9), read_at=self.now - timedelta(minutes=30))
        self.main("run")
        self.assertEqual([p["code"] for p in self.result()["problems"]], ["rows_file_went_back"])
        self.assertEqual(json.loads(state.read_text(encoding="utf-8"))["sheet"], before)

    def test_a_memory_from_before_the_times_is_read_and_what_went_then_is_not_certain(self):
        self.book.add(row(1))
        self.book.add(row(2))
        self.read(row(5, ItemGroup="NO-SUCH"), known=[row(1), row(2)])
        self.read(row(5, ItemGroup="NO-SUCH"), known=[row(1), row(2)])
        path = self.tmp / "state" / "state.json"
        first = json.loads(path.read_text(encoding="utf-8"))
        mark = first["sheet"][code(1)][1]
        for before in ({"before": {code(9): [code(1)]}}, {}):
            state = json.loads(path.read_text(encoding="utf-8"))
            state["sheet"][code(1)] = [code(1), mark, "gone"]  # as the first form of this memory said it: no time
            path.write_text(json.dumps({**state, **before}), encoding="utf-8")
            self.twice(row(5, ItemGroup="NO-SUCH"), self.like(3, 1), known=[row(2)])
            self.assertIn("AutoCount has this item as " + code(1), self.assert_same(3, 1))
        self.assertEqual((self.result()["series"], len(self.events("held"))), (first["series"], 2))  # the rest is kept: line 5 is not told again
        self.twice(self.like(4, 2))
        self.assertEqual(self.status(4), ("CREATED", ["code_changed:" + code(2)]))

    def test_a_reading_with_loading_formulas_does_not_forget_what_a_line_was(self):
        self.book.add(row(1))
        self.over = {"may_be_empty": ["UDF_StockSize"]}
        self.read(known=[row(1, UDF_StockSize="")])
        self.read(known=[row(1, UDF_StockSize="", Description="Loading...", Desc2="#REF!")])
        self.twice(self.like(2, 1, UDF_StockSize=""))
        self.assert_changed(2, 1)

    def test_without_a_memory_a_changed_code_is_held(self):
        self.book.add(row(1))
        self.read(known=[row(1)])
        (self.tmp / "state" / "state.json").unlink()
        self.twice(self.like(2, 1))
        self.assertIn("AutoCount has this item as " + code(1), self.assert_same(2, 1))

    def test_a_table_that_may_not_be_read_is_named_before_the_start(self):
        self.book.conn.execute("DELETE FROM INFORMATION_SCHEMA.COLUMNS WHERE TABLE_NAME = 'ItemBatchBalQty'")
        exit_code, out = self.main("check-schema")
        self.assertEqual((exit_code, out["ok"]), (2, False))
        self.assertIn("ItemBatchBalQty.BalQty", json.dumps(out["missing_columns"]))

    def test_stock_in_another_unit_is_counted_in_pieces(self):
        self.book.add(row(1))
        self.book.conn.execute("INSERT INTO ItemUOM (ItemCode, UOM, Rate) VALUES (?, 'BOX', 12)", (code(1),))
        self.book.stock(code(1), 1)
        self.book.stock(code(1), 2, uom="BOX")
        self.twice(self.like(2, 1))
        self.assertIn("25 in stock", self.assert_same(2, 1))

    def test_compare_counts_what_the_rules_would_have_held(self):
        for item in (row(1), self.like(2, 1), row(3), row(4, ItemCode="2000000000016")):
            self.book.add(item)
        self.put(row(1), self.like(2, 1), row(3), row(4, ItemCode="2000000000016"), name="all.json", scope="all", known=())
        exit_code, out = self.main("compare", "--rows", str(self.tmp / "queue" / "rows" / "all.json"), "--since", "2027-01-01")
        self.assertEqual((exit_code, out["rules_would_hold"]), (0, {"same_item": 2, "wrong_check_digit": 1}))
        self.assertNotIn(code(1), self.text)


class NeverTwice(PosterCase):
    """An item that is there is never touched, and no stop makes a second one."""

    def setUp(self):
        super().setUp()
        self.start()

    def test_an_existing_code_is_skipped_listed_and_never_changed(self):
        self.book.add(row(1, Price="5", Description="Old name"))
        self.book.add({**row(2), "ItemCode": "AB-2"})
        before = self.book.conn.execute("SELECT * FROM Item, ItemUOM USING (ItemCode)").fetchall()
        self.run_twice(row(1), {**row(2), "ItemCode": "ab-2"})
        self.assertEqual([(r["status"], r["reasons"]) for r in self.result()["rows"]],
                         [("DIFFERS", ["differs:Description", "differs:Price"]), ("EXISTS", ["already_there"])])
        self.assertEqual(self.bridge.saved, [])
        self.assertEqual(self.book.conn.execute("SELECT * FROM Item, ItemUOM USING (ItemCode)").fetchall(), before)

    def test_a_line_that_differs_names_each_field_with_both_values(self):
        self.book.add(row(1, Price="5.50", Description="Old name"))
        self.run_twice(row(1, Cost="", LeadTime=""))  # an empty cell never counts: it would never empty a field
        line = self.line(1)
        self.assertEqual((line["kind"], line["status"]), ("new", "DIFFERS"))
        self.assertEqual(line["fields"], [{"field": "Description", "sheet": GOOD["Description"], "autocount": "Old name", "before": None},
                                          {"field": "Price", "sheet": "129.9", "autocount": "5.5", "before": None}])
        self.assertIn("AutoCount holds another Price than the sheet. This version changes nothing in it.", line["message"])
        self.assertEqual((self.exit, self.events(), self.bridge.saved), (0, [], []))
        self.later()
        self.run_twice(row(1, Price="5.5", Description="Old name"))
        self.assertEqual((self.status(1), self.line(1)["fields"]), (("EXISTS", ["already_there"]), []))

    def test_an_item_deleted_while_the_run_reads_waits_for_the_next_run(self):
        self.book.add(row(1))
        self.put(row(1))
        with patch.object(poster.ItemReader, "item", lambda _self, _code: (None, [])):
            self.main("run")
        self.assertEqual((self.status(1), self.bridge.saved), (("WAITING", ["seen_once"]), []))

    def test_an_item_changed_after_this_tool_made_it_differs_and_is_not_told_again(self):
        self.run_twice(row(1))
        self.later()
        self.put(row(1, Price="150"))
        self.main("run")
        self.assertEqual(self.status(1), ("DIFFERS", ["differs:Price"]))
        self.assertEqual((len(self.events("created")), self.bridge.saved), (1, [code(1)]))

    def test_an_item_made_by_staff_during_the_run_is_left_alone(self):
        def on(fields):
            if len(self.bridge.saved) == 1:
                self.book.add(row(2))  # typed by staff while item 1 is being saved
            return None

        self.bridge.on = on
        self.run_twice(row(1), row(2))
        self.assertEqual(self.bridge.saved, [code(1)])
        self.assertEqual(self.status(2), ("EXISTS", ["already_there"]))

    def crash(self, saves: bool):
        """The process dies inside the save: nothing after the intent line runs."""

        class Killed(BaseException):
            pass

        def on(fields):
            if saves:
                self.bridge.save(fields)
            raise Killed()

        self.bridge.on = on
        self.put(row(1))
        self.main("run")
        self.later()
        self.put(row(1))
        with self.assertRaises(Killed):
            self.main("run")
        self.bridge.on = None

    def test_a_stop_after_the_save_makes_no_second_item(self):
        self.crash(saves=True)
        self.main("run")
        self.assertEqual(self.status(1), ("CREATED", []))
        self.assertEqual(self.bridge.saved, [code(1)])
        self.assertEqual(self.book.codes(), [code(1)])
        self.assertEqual(len(self.events("created")), 1)

    def test_a_stop_after_the_save_is_told_also_when_the_reader_drops_the_row(self):
        self.crash(saves=True)
        self.later()
        self.put(row(2))
        self.main("run")
        self.assertEqual([(e["item_code"], len(e["fields"])) for e in self.events("created")], [(code(1), 18)])

    def test_a_stop_before_the_save_waits_for_its_deadline_and_then_tries_again(self):
        self.crash(saves=False)
        self.now += timedelta(seconds=30)
        self.main("run")  # the other process may still be saving
        self.assertEqual(self.status(1), ("WAITING", ["save_not_confirmed"]))
        self.assertEqual(self.bridge.saved, [code(1)])
        self.later()
        self.put(row(1))
        self.main("run")
        self.assertEqual(self.status(1), ("CREATED", []))
        self.assertEqual(self.book.codes(), [code(1)])

    def test_nothing_else_is_saved_while_one_save_has_no_answer(self):
        def on(fields):
            raise ap.BridgeOutcomeUnknown("bridge_timeout", {"stage": "bridge_timeout", "last_step": "ItemDataAccess.SaveData"})

        self.bridge.on = on
        result = self.run_twice(row(1), row(2))
        self.assertEqual(self.bridge.saved, [code(1)])
        self.assertEqual((self.status(1), self.status(2)[0]), (("WAITING", ["save_not_confirmed"]), "READY"))
        self.assertEqual([p["code"] for p in result["problems"]], ["bridge_timeout"])

    def test_a_lost_answer_after_a_save_counts_as_created(self):
        def on(fields):
            self.bridge.save(fields)
            raise ap.BridgeOutcomeUnknown("bridge_output_unreadable")

        self.bridge.on = on
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("CREATED", []))

    def ends_in_a_check(self, exit_code=2):
        """One save, then nothing more for anybody, however many runs follow."""
        self.assertEqual((self.exit, self.status(1), self.status(2)[0]), (exit_code, ("CHECK", ["saved_but_not_found"]), "READY"))
        for _ in range(4):
            self.later()
            self.put(row(1), row(2))
            self.main("run")
        self.assertEqual((self.bridge.saved, self.status(1)), ([code(1)], ("CHECK", ["saved_but_not_found"])))
        self.assertEqual(([p["code"] for p in self.result()["problems"]], len(self.events("check"))), (["check_first"], 1))
        self.assertEqual({f["autocount"] for f in self.events("check")[0]["fields"]}, {None})

    def test_saved_but_not_found_is_never_tried_again_and_stops_everything(self):
        self.bridge.on = lambda _fields: {"saved": True, "not_taken": [], "refusal": None}
        self.run_twice(row(1), row(2))
        self.ends_in_a_check()
        # A person looked: the row is judged afresh, and one more such save stops everything again.
        self.assertEqual(self.main("resolve", "--item-code", code(1)), (0, {"ok": True, "was": "check"}))
        self.bridge.on = None
        self.main("run")
        self.assertEqual((self.status(1), self.status(2)), (("CREATED", []), ("CREATED", [])))

    def test_a_save_under_another_code_is_seen_whatever_autocount_answered(self):
        def lost():
            raise ap.BridgeOutcomeUnknown("bridge_timeout")

        for name, answer in (("a database fault", fault), ("a refusal", refusal), ("an error", lambda: {"error": "ac2_call_failed", "stage": "save"}), ("no answer", lost)):
            with self.subTest(name):
                self.setUp()

                def on(fields):
                    self.book.add({**fields, "ItemCode": "AUTO-1"}, by=USER)
                    return answer()

                self.bridge.on = on
                self.run_twice(row(1), row(2))
                self.ends_in_a_check()
                self.assertEqual([e["other_codes"] for e in self.audit() if e["event"] == "saved_but_not_found"], [["AUTO-1"]])

    def test_a_save_under_another_code_is_seen_also_when_the_rows_own_code_is_there(self):
        """Row 60: the item of the row is found after all, and AutoCount made one more under another code."""
        for name, by, was in (("the tool made both", USER, ["CREATED"]), ("staff made the row's own", OTHER_USER, ["EXISTS"]), ("the same, and AutoCount said saved", OTHER_USER, ["EXISTS"])):
            with self.subTest(name):
                self.setUp()

                def on(fields):
                    self.book.add({**fields, "ItemCode": "AUTO-1"}, by=USER)
                    self.book.add(fields, by=by, IsCalcBonusPoint="F")
                    return {"saved": True} if "said" in name else refusal("ac2_refused_duplicate", "duplicate")

                self.bridge.on = on
                self.run_twice(row(1), row(2))
                self.assertEqual((self.exit, self.status(1), self.status(2)[0]), (2, ("CHECK", ["also_under_another_code"]), "READY"))
                self.assertIn("under another code", self.events("check")[0]["message"])
                self.assertEqual([e["other_codes"] for e in self.audit() if "other_codes" in e], [["AUTO-1"]])
                for _ in range(3):
                    self.later()
                    self.put(row(1), row(2))
                    self.main("run")
                self.assertEqual((self.bridge.saved, len(self.events("check")), [p["code"] for p in self.result()["problems"]]), ([code(1)], 1, ["check_first"]))
                # A person looked, and deleted the wrong one. The next save does not find it again.
                self.book.drop_item("AUTO-1")
                self.bridge.on = None
                self.assertEqual(self.main("resolve", "--item-code", code(1)), (0, {"ok": True, "was": "check"}))
                self.later()
                self.put(row(1), row(2))
                self.main("run")
                self.assertEqual(([self.status(1)[0]], self.status(2)), (was, ("CREATED", [])))

    def test_an_item_the_user_made_before_is_not_taken_for_the_save(self):
        self.book.add({**row(50), "ItemCode": "BY-HAND-1"}, by=USER)
        self.bridge.on = lambda _fields: refusal()
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("HELD", ["refused_by_autocount"]))
        self.bridge.on = None
        self.later()
        self.run_twice(row(2), row(3))  # the tool's own items are in the audit already, so they are not listed again
        self.assertEqual([e["others"] for e in self.audit() if e["event"] == "create_intent"], [["BY-HAND-1"]] * 3)

    def test_a_stop_after_the_save_does_not_forget_that_autocount_said_saved(self):
        self.bridge.on = lambda _fields: {"saved": True, "not_taken": [], "refusal": None}
        real = poster.ItemReader.item

        def broken(reader, item_code):
            if self.bridge.saved:
                raise ap.PosterError("sql_read_failed")
            return real(reader, item_code)

        with patch.object(poster.ItemReader, "item", broken):
            self.run_twice(row(1), row(2))
        self.assertEqual([p["code"] for p in self.result()["problems"]], ["sql_read_failed"])
        self.later()
        self.put(row(1), row(2))
        self.exit = self.main("run")[0]
        self.ends_in_a_check()

    def test_a_save_that_ran_out_of_time_is_not_started_again_before_its_deadline(self):
        self.run_twice(row(1))
        seconds = settings(self.tmp)["ac2"]["bridge_timeout_seconds"]
        self.assertGreater(self.bridge.deadlines[0], self.now + timedelta(seconds=seconds))

    def test_every_line_of_the_audit_is_on_the_disk_before_the_save(self):
        synced, real = [], os.fsync
        audit = self.tmp / "state" / "audit.jsonl"

        def fsync(fd):
            real(fd)
            synced.append(audit.stat().st_size)

        def on(_fields):
            self.assertEqual((synced[-1], self.audit()[-1]["event"]), (audit.stat().st_size, "create_intent"))

        self.bridge.on = on
        with patch.object(poster.os, "fsync", fsync):
            self.run_twice(row(1))
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_an_open_save_cannot_be_resolved(self):
        self.crash(saves=False)
        self.assertEqual(self.main("resolve", "--item-code", code(1)), (2, {"ok": False, "error": "item_code_not_waiting"}))
        self.main("run")
        self.assertEqual((self.status(1), self.bridge.saved), (("WAITING", ["save_not_confirmed"]), [code(1)]))

    def test_an_item_autocount_says_it_saved_is_ours_whatever_name_it_carries(self):
        self.bridge.on = lambda fields: self.book.add(fields, by="SERVICE", IsCalcBonusPoint="F") or {"saved": True}
        self.run_twice(row(1))
        self.assertEqual((self.status(1), len(self.events("created"))), (("CREATED", []), 1))

    def test_an_item_staff_made_at_the_same_moment_is_not_ours(self):
        def on(fields):
            self.book.add(fields, by=OTHER_USER)
            return refusal("ac2_refused_duplicate", "duplicate")

        self.bridge.on = on
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("EXISTS", ["already_there"]))
        self.assertEqual(self.events(), [])

    def test_an_item_that_was_made_and_deleted_is_not_made_again(self):
        self.run_twice(row(1))
        self.book.drop_item(code(1))
        self.later()
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("HELD", ["made_before_and_gone"]))
        self.assertEqual(self.bridge.saved, [code(1)])
        self.main("resolve", "--item-code", code(1))
        self.later()
        self.run_twice(row(1))
        self.assertEqual(self.bridge.saved, [code(1)] * 2)

    def test_a_damaged_audit_stops_the_run(self):
        path = self.tmp / "state" / "audit.jsonl"
        good = path.read_bytes()
        for damaged in (good[:-1], good + b"{}\n", good + b"nonsense\n"):
            path.write_bytes(damaged)
            self.assertEqual(self.main("run"), (2, {"ok": False, "error": "audit_line_invalid"}))

    def test_the_state_of_another_book_is_refused(self):
        self.book = self.new_book(database=ap.LIVE_BOOK)
        self.assertEqual(self.main("run", book=ap.LIVE_BOOK, live_ok=True), (2, {"ok": False, "error": "state_of_another_book"}))

    def test_losing_the_memory_only_makes_rows_wait_again(self):
        self.put(row(1))
        self.main("run")
        (self.tmp / "state" / "state.json").write_text("{", encoding="utf-8")
        self.later()
        self.put(row(1))
        self.main("run")
        self.assertEqual(self.status(1), ("WAITING", ["seen_once"]))

    def test_one_run_at_a_time(self):
        with ap.run_lock(self.tmp / "state"):
            self.assertEqual(self.main("run")[0], ap.EXIT_LOCKED)


class Brakes(PosterCase):
    """What stops a run: the cap, the clock, the STOP file, failures, a wrong read-back, a refused login or user."""

    def setUp(self):
        super().setUp()
        self.start()

    def test_at_most_20_items_a_run_and_the_rest_next_time(self):
        many = [row(n) for n in range(1, 26)]
        self.run_twice(*many)
        self.assertEqual(len(self.bridge.saved), 20)
        self.assertEqual(self.result()["counts"], {"CREATED": 20, "READY": 5})
        self.later()
        self.put(*many)
        self.main("run")
        self.assertEqual(self.result()["counts"], {"CREATED": 25})
        self.assertEqual(len(set(self.bridge.saved)), 25)

    def test_the_rows_that_wait_longest_go_first(self):
        self.put(row(9))
        self.main("run")
        self.later(5)
        self.put(row(1), row(9))
        self.main("run")
        self.later()
        self.put(row(1), row(9))
        self.main("run", max_new_items_per_run=1)
        self.assertEqual(self.bridge.saved, [code(9)])

    def test_no_new_save_after_the_run_budget(self):
        self.bridge.on = lambda _fields: setattr(self, "now", self.now + timedelta(seconds=100))
        self.run_twice(*(row(n) for n in range(1, 6)))
        self.assertEqual(len(self.bridge.saved), 2)

    def test_the_stop_file_ends_the_run_before_the_next_item(self):
        stop = self.tmp / "state" / "STOP"
        self.bridge.on = lambda _fields: stop.touch()
        result = self.run_twice(row(1), row(2))
        self.assertEqual((self.exit, len(self.bridge.saved), result["result"]), (3, 1, "stopped"))
        self.assertEqual(self.status(1), ("CREATED", []))
        self.later()
        self.assertEqual(self.main("run")[0], 3)

    def test_three_failures_in_a_row_stop_the_run(self):
        self.bridge.on = lambda _fields: {"error": "ac2_call_failed", "stage": "save"}
        result = self.run_twice(*(row(n) for n in range(1, 6)))
        self.assertEqual(len(self.bridge.saved), 3)
        self.assertEqual([p["code"] for p in result["problems"]], ["ac2_call_failed", "three_failures_in_a_row"])
        self.assertEqual(self.exit, 2)

    def test_a_save_that_fails_three_times_is_held(self):
        self.bridge.on = lambda _fields: {"error": "ac2_call_failed", "stage": "save"}
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("WAITING", ["save_failed"]))
        for _ in range(4):
            self.later()
            self.put(row(1))
            self.main("run")
        self.assertEqual(self.status(1), ("HELD", ["could_not_save"]))
        self.assertEqual(len(self.bridge.saved), 3)

    def test_a_refused_item_is_held_until_the_row_changes(self):
        self.bridge.on = lambda _fields: refusal(hints="required")
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("HELD", ["refused_by_autocount"]))
        self.later()
        self.run_twice(row(1))
        self.assertEqual(len(self.bridge.saved), 1)
        self.assertEqual(len(self.events("held")), 1)
        self.bridge.on = None
        self.later()
        self.run_twice(row(1, Price="140"))
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_a_passing_fault_is_a_failed_save_and_tried_again(self):
        for n, answer in enumerate((fault(), fault("System.TimeoutException"), fault(not_taken=["ItemGroup"])), start=1):
            with self.subTest(n=n):
                self.bridge.on = lambda _fields: dict(answer)
                self.run_twice(row(n))
                self.assertEqual(self.status(n), ("WAITING", ["save_failed"]))
                self.bridge.on = None
                self.later()
                self.put(row(n))
                self.main("run")
                self.assertEqual(self.status(n), ("CREATED", []))
                self.later()

    def test_a_fault_that_stays_is_held_after_three_tries_without_blaming_the_row(self):
        self.bridge.on = lambda _fields: fault()
        self.run_twice(row(1))
        for _ in range(4):
            self.later()
            self.put(row(1))
            self.main("run")
        self.assertEqual((self.status(1), len(self.bridge.saved)), (("HELD", ["could_not_save"]), 3))

    def test_a_value_that_is_refused_without_autocounts_own_exception_is_still_a_refusal(self):
        for n, (answer, reason) in enumerate(((fault("System.Data.NoNullAllowedException"), "refused_by_autocount"),
                                              (fault("System.ArgumentException", not_taken=["UDF_StockSize"]), "not_taken:UDF_StockSize")), start=1):
            self.bridge.on = lambda _fields: answer
            self.run_twice(row(n))
            self.assertEqual(self.status(n), ("HELD", [reason]))
            self.later()

    def test_a_good_login_ends_the_count_of_refused_ones(self):
        for refused in (True, True, False, True, True):
            self.bridge.on = (lambda _fields: dict(LOGIN_REFUSED)) if refused else None
            n = 1 if len(self.bridge.saved) < 3 else 2
            self.run_twice(row(n)) if n not in self.__dict__.setdefault("seen", set()) else (self.later(), self.put(row(n)), self.main("run"))
            self.seen.add(n)
        self.bridge.on = None
        self.later()
        self.put(row(2))
        self.main("run")  # only two refusals in a row, so this run may try
        self.assertEqual(self.status(2), ("CREATED", []))

    def test_a_field_this_autocount_does_not_take_is_named(self):
        self.bridge.on = lambda _fields: {"saved": False, "not_taken": ["LeadTime", "something else"], "refusal": None}
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("HELD", ["not_taken:LeadTime"]))

    def test_an_item_that_reads_back_different_stops_all_creating_until_resolved(self):
        self.bridge.lose = ("LeadTime", "Cost")
        result = self.run_twice(row(1), row(2))
        self.assertEqual(self.bridge.saved, [code(1)])
        self.assertEqual(self.status(1), ("CHECK", ["reads_back_different:LeadTime", "reads_back_different:Cost"]))
        self.assertEqual(([p["code"] for p in result["problems"]], self.exit), (["check_first"], 2))
        self.bridge.lose = ()
        self.later()
        self.put(row(2))  # the item is in AutoCount's list by now, so the sheet reader leaves it out
        self.main("run")
        self.assertEqual((self.status(1)[0], self.bridge.saved), ("CHECK", [code(1)]))
        self.assertEqual(len(self.events("check")), 1)
        told = {f["field"]: (f["sheet"], f["autocount"]) for f in self.line(1)["fields"]}
        self.assertEqual((told["LeadTime"], told["Price"], self.line(1)["fields"]), ((GOOD["LeadTime"], "changed by AutoCount"), ("129.9", "129.9"), self.events("check")[0]["fields"]))
        self.assertEqual(self.main("resolve", "--item-code", code(1)), (0, {"ok": True, "was": "check"}))
        self.book.conn.execute("UPDATE Item SET LeadTime = ?", (GOOD["LeadTime"],))  # what the person put right in AutoCount
        self.book.conn.execute("UPDATE ItemUOM SET Cost = ?", (GOOD["Cost"],))
        self.later()
        self.put(row(1), row(2))
        self.main("run")
        self.assertEqual((self.status(1), self.status(2)), (("CREATED", []), ("CREATED", [])))
        self.assertEqual([e["item_code"] for e in self.events("created")], [code(2)])  # item 1 was told as a check

    def test_a_second_unit_or_another_base_unit_is_a_difference(self):
        for sql in ("UPDATE Item SET BaseUOM = 'BOX'", "INSERT INTO ItemUOM (ItemCode, UOM) VALUES ('%s', 'BOX')" % code(2)):
            with self.subTest(sql):
                self.bridge.on = lambda fields: self.bridge.save(fields) and self.book.conn.execute(sql) and {"saved": True}
                n = 1 if "BaseUOM" in sql else 2
                self.run_twice(row(n))
                self.assertIn("reads_back_different:UOM", self.status(n)[1])
                self.main("resolve", "--item-code", code(n))
                self.later()

    def test_a_refused_login_ends_the_run_and_after_three_waits_for_the_night(self):
        self.bridge.on = lambda _fields: dict(LOGIN_REFUSED)
        result = self.run_twice(row(1), row(2))
        self.assertEqual((len(self.bridge.saved), [p["code"] for p in result["problems"]]), (1, [ap.LOGIN_REFUSED]))
        self.assertEqual(self.status(1), ("WAITING", ["save_failed"]))
        for _ in range(4):
            self.later()
            self.put(row(1), row(2))
            self.main("run")
        self.assertEqual(len(self.bridge.saved), 3)
        self.assertEqual([p["code"] for p in self.result()["problems"]], [ap.LOGIN_REFUSED])
        self.now = datetime(2027, 1, 12, 0, 12, tzinfo=SGT)
        for tries in (4, 4):  # one try a night
            self.put(row(1), row(2))
            self.main("run")
            self.assertEqual(len(self.bridge.saved), tries)
            self.later()
        self.now = datetime(2027, 1, 13, 0, 12, tzinfo=SGT)
        self.bridge.on = None
        self.put(row(1), row(2))
        self.main("run")
        self.assertEqual(self.result()["counts"], {"CREATED": 2})  # a refused login never uses up an item's tries

    def test_the_user_must_have_exactly_the_expected_rights(self):
        cases = (("sa", "ac2_credential_sa_refused", {}), ("Admin", "ac2_user_refused", {}), (USER, "ac2_user_refused", {"admins": (USER,)}),
                 (USER, "ac2_rights_differ", {"rights": (*RIGHTS, "STK_ITEM_EDIT")}), (USER, "ac2_rights_differ", {"rights": ()}))
        self.put(row(1))
        self.main("run")
        for user, problem, book in cases:
            with self.subTest(problem=problem, book=book):
                self.user, self.book = user, self.new_book(**book)
                self.later()
                self.put(row(1))
                self.assertEqual(self.main("run")[1]["problems"], [problem])
        self.assertEqual((self.bridge.saved, self.sessions), ([], 0))

    def test_a_user_without_a_group_is_fine_and_what_is_not_right_is_named(self):
        """Row 122. The rights are the user's own here."""
        def book(*rights, **kw):
            self.book = self.new_book(rights=(), **kw)
            self.bridge = FakeBridge(self.book)
            self.book.conn.execute("DELETE FROM UsersGroup WHERE UserGroupID = 'ITEM-GROUP'")
            self.book.conn.executemany("INSERT INTO AccessRight VALUES (?, ?)", [(r, USER) for r in rights])

        extra = [f"STK_EXAMPLE_{n}" for n in range(7)]
        for rights, kw, reasons, words in ((RIGHTS, {}, [], ""), ((), {}, ["missing:STK_ITEM_NEW"], " Missing: STK_ITEM_NEW."),
                                    ((*RIGHTS, "STK_ITEM_EDIT"), {}, ["not_expected:STK_ITEM_EDIT"], " Not expected: STK_ITEM_EDIT."),
                                    (extra, {}, ["missing:STK_ITEM_NEW", *("not_expected:" + r for r in extra)], f" Missing: STK_ITEM_NEW. Not expected: {', '.join(extra[:5])} and 2 more."),
                                    (RIGHTS, {"admins": (USER,)}, ["in_admins"], None)):
            with self.subTest(reasons):
                self.setUp()
                self.start()
                book(*rights, **kw)
                exit_code, out = self.main("check-rights", "--user", USER)
                self.assertEqual((exit_code, out["ok"], out["reasons"]), (2 if reasons else 0, not reasons, reasons))
                result = self.run_twice(row(1))
                if not reasons:
                    self.assertEqual(self.status(1), ("CREATED", []))
                elif words is not None:
                    self.assertEqual([p["message"] for p in result["problems"]], [poster.PROBLEMS["ac2_rights_differ"] + words])
                    self.assertEqual(self.events("problem")[-1]["message"], poster.PROBLEMS["ac2_rights_differ"] + words)
                self.assertEqual(bool(self.bridge.saved), not reasons)

    def test_other_words_about_the_rights_are_told_again(self):
        self.start()
        for extra in ("STK_ITEM_EDIT", "STK_ITEM_EDIT", "STK_ITEM_DELETE"):
            self.book.conn.execute("DELETE FROM AccessRight WHERE CmdID LIKE 'STK_ITEM_%' AND CmdID <> 'STK_ITEM_NEW'")
            self.book.conn.execute("INSERT INTO AccessRight VALUES (?, ?)", (extra, USER))
            self.run_twice(row(1))
        self.assertEqual([e["message"].rsplit(": ", 1)[1] for e in self.events("problem")], ["STK_ITEM_EDIT.", "STK_ITEM_DELETE."])

    def test_a_name_without_any_right_is_not_fine_when_no_rights_are_set(self):
        self.over = {"dry_run": True, "ac2": {"expected_rights": []}}
        self.assertEqual(self.main("check-rights", "--user", "NOBODY")[1]["reasons"], ["expected_rights_not_set"])


class NewStyle(PosterCase):
    """Row 123: a style number that AutoCount lacks is added once, right before the first item that has it, and told."""

    NEW = "EX-2001"

    def setUp(self):
        super().setUp()
        self.over = {"new_item_class": "send"}
        self.start()

    def styles(self) -> list[str]:
        return [r[0] for r in self.book.conn.execute("SELECT ItemClass FROM ItemClass WHERE ItemClass NOT IN ('', 'CLASS-EX')")]

    def told(self) -> list[tuple[str, str, str]]:
        return [(e["item_code"], e["fields"][0]["sheet"], e["message"]) for e in self.events("new_class")]

    def again(self, *items, **over) -> None:
        self.later()
        self.put(*items)
        self.main("run", **over)

    MADE = "AutoCount has the new style number EX-2001 now."

    def test_on_hold_nothing_is_added_or_asked(self):
        """`hold` is the default, and it is as it was before this version."""
        for over in ({}, {"new_item_class": "hold"}):
            with self.subTest(over):
                self.setUp()
                self.over = over
                self.book.texts.clear()
                self.run_twice(row(1, ItemClass=self.NEW), row(2, ItemClass="CLASS-EY"), row(3, ItemClass="NO-DIGIT"), row(4))
                for n, style in ((1, self.NEW), (2, "CLASS-EY"), (3, "NO-DIGIT")):
                    self.assertEqual((self.status(n), self.line(n)["message"]), (("HELD", ["unknown:ItemClass"]), "AutoCount does not know this ItemClass. Add it in AutoCount or correct the sheet."))
                self.assertEqual((self.status(4), self.bridge.saved, self.bridge.payload["new_class"]), (("CREATED", []), [code(4)], ""))
                self.assertEqual((self.styles(), self.events("new_class")), ([], []))
                self.assertNotIn(poster.ItemReader.texts["item_class"], self.book.texts)

    def test_it_is_added_with_its_item_and_told(self):
        self.run_twice(row(1, ItemClass=self.NEW), row(2, ItemBrand="NEW-ONE"))
        self.assertEqual((self.status(1), self.status(2)), (("CREATED", []), ("HELD", ["unknown:ItemBrand"])))
        self.assertEqual((self.styles(), self.bridge.payload["new_class"], self.told()), ([self.NEW], self.NEW, [(code(1), self.NEW, self.MADE)]))
        self.assertEqual(self.events("new_class")[0]["fields"][1], {"field": "ItemBrand", "sheet": "BRAND-EX", "autocount": None, "before": None})
        for _ in range(3):
            self.again(row(1, ItemClass=self.NEW))
        self.assertEqual(len(self.told()), 1)

    def test_two_items_of_one_new_style_in_one_run_add_it_once(self):
        self.run_twice(row(1, ItemClass=self.NEW), row(2, ItemClass=self.NEW.lower()), row(3, ItemClass=self.NEW))
        self.assertEqual([self.status(n) for n in (1, 2, 3)], [("CREATED", [])] * 3)
        self.assertEqual((self.bridge.classes, self.styles(), self.told()), ([self.NEW], [self.NEW], [(code(1), self.NEW, self.MADE)]))
        self.assertEqual([e["fields"]["ItemClass"] for e in self.audit() if e["event"] == "create_intent"], [self.NEW] * 3)

    def test_a_line_with_any_other_fault_adds_nothing(self):
        self.run_twice(row(1, ItemClass=self.NEW, Price="0"), row(2, ItemClass=self.NEW, ItemCode="2000000000000"), row(3, ItemClass="S" * 20 + "1"), row(4, ItemClass=self.NEW, Cost=""))
        self.assertEqual({r["status"] for r in self.result()["rows"]}, {"HELD", "WAITING"})
        self.assertEqual(self.status(3), ("HELD", ["too_long:ItemClass"]))
        self.assertEqual((self.bridge.saved, self.styles(), self.told()), ([], [], []))

    def test_an_item_that_is_refused_after_its_style_was_added(self):
        """The style stays and is told; the corrected line finds it and does not add it twice."""
        self.bridge.on = lambda _fields: refusal()
        self.run_twice(row(1, ItemClass=self.NEW))
        self.assertEqual((self.status(1), self.styles()), (("HELD", ["refused_by_autocount"]), [self.NEW]))
        self.assertEqual(self.told(), [(code(1), self.NEW, self.MADE + " Its item is not in AutoCount yet.")])
        self.bridge.on = None
        self.again(row(1, ItemClass=self.NEW, Description="Corrected"))
        self.again(row(1, ItemClass=self.NEW, Description="Corrected"))
        self.assertEqual((self.status(1), self.bridge.classes, len(self.told())), (("CREATED", []), [self.NEW], 1))

    def test_a_run_that_stops_between_the_style_and_the_item(self):
        class Killed(BaseException):
            pass

        def stop(*_):
            raise Killed()

        def lost(*_):
            raise ap.BridgeOutcomeUnknown("bridge_timeout")

        for name, where, how, there in (("between", "on", stop, True), ("before", "on_class", stop, False), ("between, without an answer", "on", lost, True)):
            with self.subTest(name):
                self.setUp()
                setattr(self.bridge, where, how)
                self.put(row(1, ItemClass=self.NEW))
                self.main("run")
                try:
                    self.again(row(1, ItemClass=self.NEW))
                except Killed:
                    pass
                setattr(self.bridge, where, None)
                self.assertEqual(self.styles(), [self.NEW] if there else [])
                self.now += timedelta(seconds=30)
                self.main("run")  # the other process may still be at work
                self.assertEqual(self.status(1), ("WAITING", ["save_not_confirmed"]))
                self.assertEqual(self.told(), [(code(1), self.NEW, self.MADE + " Its item is not in AutoCount yet.")] if there else [])
                self.again(row(1, ItemClass=self.NEW))
                self.assertEqual((self.status(1), self.styles(), len(self.told())), (("CREATED", []), [self.NEW], 1))
                self.assertEqual(len(self.bridge.classes), 1 if there else 2)

    def test_a_style_is_told_also_when_its_line_is_gone_after_a_stop(self):
        self.bridge.on = lambda _fields: fault()
        self.run_twice(row(1, ItemClass=self.NEW))
        (self.tmp / "state" / "state.json").unlink()  # nothing of that run was remembered
        self.again(row(2))
        self.assertEqual(self.told(), [(code(1), self.NEW, self.MADE + " Its item is not in AutoCount yet.")])

    def test_a_refused_style_is_held_until_it_is_corrected_or_added_by_hand(self):
        def no(_style):
            return {**refusal(call="ItemClassCommand.SaveItemClass"), "new_class": "refused"}

        self.bridge.on_class = no
        self.run_twice(row(1, ItemClass=self.NEW))
        for _ in range(2):
            self.assertEqual(self.status(1), ("HELD", ["new_class_refused:" + self.NEW]))
            self.assertEqual((self.bridge.saved, self.styles(), self.told()), ([code(1)], [], []))
            self.again(row(1, ItemClass=self.NEW))
        self.book.conn.execute("INSERT INTO ItemClass VALUES (?)", (self.NEW,))
        self.again(row(1, ItemClass=self.NEW))
        self.assertEqual((self.status(1), self.told(), self.bridge.payload["new_class"]), (("CREATED", []), [], ""))

    def test_a_missing_right_is_named_and_holds_only_lines_with_a_new_style(self):
        for how in ({"code": "ac2_refused_no_access_right"}, {"hints": "item_code,access_right"}):
            with self.subTest(how):
                self.setUp()
                self.bridge.on_class = lambda _style, how=how: {**refusal(call="ItemClassCommand.NewItemClass", **how), "new_class": "refused"}
                new = [row(n, ItemClass=f"EX-{3000 + 111 * n}") for n in range(1, 25)]
                self.run_twice(*new, row(30), row(31))
                reason = "new_class_right:STK_ITEMCLASS_NEW"
                self.assertEqual([self.status(n) for n in (1, 2, 24, 30, 31)], [("WAITING", [reason])] * 3 + [("CREATED", [])] * 2)
                self.assertIn("lacks the right STK_ITEMCLASS_NEW", self.line(24)["message"])
                self.assertEqual([p["code"] for p in self.result()["problems"]], ["new_class_right"])
                for _ in range(4):  # one try a run, and nobody gives up
                    self.again(*new, row(30), row(31))
                self.assertEqual((len(self.bridge.classes), len(self.events("problem")), self.styles()), (5, 1, []))
                self.bridge.on_class = None
                self.again(*new, row(30), row(31))
                self.assertEqual(self.result()["counts"], {"CREATED": 22, "READY": 4})

    def test_a_style_that_was_saved_and_is_not_there_stops_everything(self):
        self.bridge.on_class = lambda _style: {**fault(), "new_class": "saved"}
        self.run_twice(row(1, ItemClass=self.NEW), row(2))
        for _ in range(2):
            self.assertEqual((self.status(1), self.status(2)[0], self.bridge.saved), (("CHECK", ["class_saved_but_not_found:" + self.NEW]), "READY", [code(1)]))
            self.assertEqual(([p["code"] for p in self.result()["problems"]], len(self.events("check")), self.told()), (["check_first"], 1, []))
            self.again(row(1, ItemClass=self.NEW), row(2))
        self.bridge.on_class = None
        self.assertEqual(self.main("resolve", "--item-code", code(1)), (0, {"ok": True, "was": "check"}))
        self.main("run")
        self.assertEqual((self.status(1), self.status(2)), (("CREATED", []), ("CREATED", [])))

    def test_a_style_that_staff_add_at_the_same_moment_is_not_ours(self):
        def staff(style):
            self.bridge.add_class(style)
            return {**refusal(call="ItemClassCommand.SaveItemClass", hints="duplicate"), "new_class": "refused"}

        self.bridge.on_class = staff
        self.run_twice(row(1, ItemClass=self.NEW))
        self.assertEqual(self.status(1), ("WAITING", ["save_failed"]))
        self.again(row(1, ItemClass=self.NEW))
        self.assertEqual((self.status(1), self.told(), self.bridge.classes), (("CREATED", []), [], [self.NEW]))

    def test_a_style_that_a_failed_save_stored_all_the_same_is_told(self):
        """Row 127: a time-out, or another error after the style was stored. Only a duplicate says that somebody else added it."""
        for answer in (fault(), refusal(), fault("System.InvalidOperationException")):
            with self.subTest(answer["refusal"]):
                self.setUp()

                def stored(style, answer=answer):
                    self.bridge.add_class(style)
                    return {"saved": False, "new_class": "refused", "refusal": {**answer["refusal"], "call": "ItemClassCommand.SaveItemClass"}}

                self.bridge.on_class = stored
                self.run_twice(row(1, ItemClass=self.NEW))
                self.assertEqual((self.status(1), self.told()), (("WAITING", ["save_failed"]), [(code(1), self.NEW, self.MADE + " Its item is not in AutoCount yet.")]))
                self.again(row(1, ItemClass=self.NEW))
                self.assertEqual((self.status(1), self.bridge.classes, len(self.told())), (("CREATED", []), [self.NEW], 1))

    def test_a_refusal_before_the_save_while_staff_add_the_style_is_not_ours(self):
        for call in ("ItemClassCommand.Create", "ItemClassCommand.NewItemClass"):
            with self.subTest(call):
                self.setUp()
                self.bridge.on_class = lambda style, call=call: self.bridge.add_class(style) or {**refusal(call=call), "new_class": "refused"}
                self.run_twice(row(1, ItemClass=self.NEW))
                self.again(row(1, ItemClass=self.NEW))
                self.assertEqual((self.status(1), self.told()), (("CREATED", []), []))

    def test_an_item_saved_in_another_book_with_its_style_is_named_too(self):
        """Row 125: the two server names point to two books. Also when the run stopped right after AutoCount's answer."""
        for stops in (False, True):
            with self.subTest(stops=stops):
                self.setUp()
                self.bridge.add_class = lambda _style: None
                self.bridge.on = lambda _fields: {"saved": True, "new_class": "saved", "refusal": None}
                if stops:
                    with patch.object(poster.Poster, "_settle", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                        self.run_twice(row(1, ItemClass=self.NEW))
                    self.again(row(1, ItemClass=self.NEW), row(2))
                else:
                    self.run_twice(row(1, ItemClass=self.NEW), row(2))
                self.assertEqual(self.status(1), ("CHECK", ["class_saved_but_not_found:" + self.NEW, "saved_but_not_found"]))
                message = self.events("check")[0]["message"]
                self.assertEqual(message, f"AutoCount saved style number {self.NEW} and its item, but has neither. Both may be in another book.")
                self.assertLessEqual(len(message), poster.EMAIL_SHOWS)  # the email hides none of it
                self.assertEqual((self.bridge.saved, self.told()), ([code(1)], []))

    def test_a_missing_right_lets_a_line_go_on_whose_style_came_in_this_run(self):
        """The right is taken away in the middle of a run: line 3 has the style that line 1 brought."""
        other = "EX-5555"
        self.bridge.on_class = lambda style: {**refusal(call="ItemClassCommand.NewItemClass", hints="access_right"), "new_class": "refused"} if style == other else None
        self.run_twice(row(1, ItemClass=self.NEW), row(2, ItemClass=other), row(3, ItemClass=self.NEW), row(4, ItemClass=other))
        right = ("WAITING", ["new_class_right:STK_ITEMCLASS_NEW"])
        self.assertEqual([self.status(n) for n in (1, 2, 3, 4)], [("CREATED", []), right, ("CREATED", []), right])

    def test_losing_the_memory_tells_the_styles_of_the_last_14_days_again_and_no_older(self):
        self.run_twice(row(1, ItemClass=self.NEW))
        self.later(15 * 24 * 60)
        self.run_twice(row(2, ItemClass="EX-5555"))
        state = self.tmp / "state" / "state.json"
        self.assertEqual([k for k in json.loads(state.read_text(encoding="utf-8"))["told"] if k.startswith("class:")], ["class:ex-5555"])  # the old one is not kept for ever
        state.unlink()
        self.again()
        self.assertEqual([style for _code, style, _message in self.told()], ["EX-5555"])

    def test_a_dry_run_names_it_and_adds_nothing(self):
        self.run_twice(row(1, ItemClass=self.NEW), dry_run=True)
        self.assertEqual((self.status(1), self.line(1)["message"]), (("WOULD_CREATE", ["new_class:" + self.NEW]), "The style number EX-2001 is new. AutoCount gets it together with this item."))
        self.assertEqual((self.styles(), self.events()), ([], []))

    # nearly the same as another one ---------------------------------------

    def near(self, there: dict, typed: dict, reason: str | None) -> None:
        """Item 1 is in AutoCount as `there`; line 2 has the new style number `typed`."""
        self.setUp()
        self.over["may_be_empty"] = ["ItemBrand", "Desc2", "UDF_StockGender"]
        self.book.conn.executemany("INSERT INTO ItemClass VALUES (?)", [(there["ItemClass"],)])
        self.book.conn.executemany("INSERT INTO ItemBrand VALUES (?)", [("OTHER-BRAND",), ("OTHER BRAND",)])
        self.book.add(row(1, **{"Desc2": "Example Jacket", **there}))
        line_ = row(2, **{"Desc2": "Example Jacket", **typed})
        self.run_twice(line_)
        self.assertEqual(self.status(2), ("CREATED", []) if reason is None else ("HELD", [reason]))
        self.assertEqual(self.bridge.classes, [] if reason else [typed["ItemClass"]])
        if reason:
            self.assertLessEqual(len(self.line(2)["message"]), poster.EMAIL_SHOWS)

    def test_a_number_that_looks_the_same_is_held_whatever_the_name(self):
        for typed in ("EX 2001", "ex.2001", "EX-2OO1", "EX-200I", "EX-200l", "ＥＸ-2001"):
            with self.subTest(typed):
                self.near({"ItemClass": "EX-2001"}, {"ItemClass": typed, "Desc2": "Another name"}, "near_class:EX-2001:" + typed)

    def test_one_typing_mistake_with_the_same_name_is_held(self):
        for typed in ("1101243", "1101235", "110123", "11012344", "1101224", "2101234"):
            with self.subTest(typed):
                self.near({"ItemClass": "1101234"}, {"ItemClass": typed, "Desc2": "EXAMPLE  Jacket."}, "near_class:1101234:" + typed)
        self.assertEqual(self.line(2)["message"], "Style number 2101234 is new, and nearly the same as 1101234 in AutoCount.")

    def test_a_neighbour_that_is_another_product_goes_in(self):
        """Vendors count on: the next number is another style, or the same one for the other gender."""
        for there, typed in (({}, {"Desc2": "Example Trousers"}), ({}, {"UDF_StockGender": "W"}), ({"ItemBrand": "OTHER-BRAND"}, {}), ({}, {"ItemClass": "1101299"})):
            with self.subTest(there=there, typed=typed):
                self.near({"ItemClass": "1101234", **there}, {"ItemClass": "1101235", **typed}, None)

    def vendor(self, *split: str, name: str = "Example Cap", brand: str = "BRAND-EX", first: int = 60) -> None:
        """Three products of a vendor that numbers its styles one after the other: 5506001, 5506002 and so on have one name. `split`: the
        heading that differs from one number to the next, such as the colour."""
        for product in range(3):
            self.product(*split, name=name and f"{name} {product}", brand=brand, first=first + 3 * product)

    def product(self, *split: str, name: str = "Example Cap", brand: str = "BRAND-EX", first: int = 60) -> None:
        for n in range(3):
            style = f"550{first}0{n + 1}"
            self.book.conn.execute("INSERT INTO ItemClass VALUES (?)", (style,))
            self.book.add(row(first + n, ItemClass=style, Desc2=name, ItemBrand=brand, **{h: f"{h[-4:]} {n}" for h in split}))

    def there(self, *items: dict) -> None:
        for n, item in enumerate(items, start=40):
            self.book.conn.execute("INSERT INTO ItemClass SELECT ? WHERE NOT EXISTS (SELECT 1 FROM ItemClass WHERE ItemClass = ?)", (item["ItemClass"],) * 2)
            self.book.add(row(n, **{"Desc2": "Example Vest", **item}))

    WAYS = (("UDF_StockColour",), ("UDF_StockSize",), ("UDF_StockColour", "UDF_StockSize"), ())

    def test_a_vendor_that_gives_each_colour_or_size_its_own_number_is_not_asked_about(self):
        """Row 137. AutoCount's own items say how a brand numbers its styles; nobody keeps a list."""
        for split in self.WAYS:
            other = {h: "Another" for h in split}
            for known in (False, True):
                with self.subTest(split=split, known=known):
                    self.setUp()
                    if known:
                        self.vendor(*split)
                    self.there({"ItemClass": "1101234"})
                    self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", **other))
                    self.assertEqual(self.status(1), ("CREATED", []) if known else ("HELD", ["near_class:1101234:1101235"]))

    def test_only_what_the_brand_itself_does_in_the_same_way_counts(self):
        line = {"ItemClass": "1101235", "Desc2": "Example Vest", "UDF_StockColour": "Another"}
        for what, vendor in (("another brand", {"split": ("UDF_StockColour",), "brand": "OTHER-BRAND"}), ("another way", {"split": ("UDF_StockSize",)}), ("no name", {"split": ("UDF_StockColour",), "name": ""})):
            with self.subTest(what):
                self.setUp()
                self.vendor(*vendor.pop("split"), **vendor)
                self.there({"ItemClass": "1101234"})
                self.run_twice(row(1, **line))
                self.assertEqual(self.status(1)[0], "HELD")

    def test_two_products_are_no_habit_however_many_numbers_they_have(self):
        """Row 138: three colours of one product are three pairs already, and say nothing about the brand's other products."""
        for products, status in ((1, "HELD"), (2, "HELD"), (3, "CREATED")):
            with self.subTest(products):
                self.setUp()
                for n in range(products):
                    self.product("UDF_StockColour", name=f"Example Cap {n}", first=60 + 3 * n)
                self.there({"ItemClass": "1101234"})
                self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockColour="Another"))
                self.assertEqual(self.status(1)[0], status)

    def test_one_product_lets_no_dragged_or_copied_number_in(self):
        """Row 138, the reviewer's cases: numbers dragged over the sizes, a wrong number copied over a new colour, and a line told before."""
        self.product("UDF_StockSize")
        self.product("UDF_StockColour", first=70, name="Example Scarf")
        self.there(*({"ItemClass": "1201234", "Desc2": "Example Shirt", "UDF_StockColour": "Red", "UDF_StockSize": size} for size in "SML"))
        dragged = [row(n, ItemClass=f"110123{n}", Desc2="Example Vest", UDF_StockSize=f"Size {n}") for n in range(1, 7)]
        copied = [row(n, ItemClass="1201235", Desc2="Example Shirt", UDF_StockColour="Blue", UDF_StockSize=size) for n, size in enumerate("SML", start=7)]
        self.run_twice(*dragged, *copied)
        self.assertEqual(({self.status(n)[0] for n in range(1, 10)}, self.bridge.saved), ({"HELD"}, []))
        self.product("UDF_StockColour", first=80, name="Example Mug")
        self.again(*dragged, *copied)
        self.assertEqual(({self.status(n)[0] for n in range(1, 10)}, self.bridge.saved), ({"HELD"}, []))

    def test_a_number_that_goes_in_beside_a_near_one_is_told_with_it(self):
        """Row 138: the rule lets it in, as the brand numbers its colours apart. Whether it is right only a person can see."""
        self.vendor("UDF_StockColour")
        self.there({"ItemClass": "1101234"})
        line_ = row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockColour="Another")
        other = row(2, ItemClass="1109999", Desc2="Example Shirt")
        self.run_twice(line_, other, dry_run=True)
        self.assertEqual((self.status(1), self.status(2)), (("WOULD_CREATE", ["new_class:1101235", "class_is_near:1101234"]), ("WOULD_CREATE", ["new_class:1109999"])))
        self.run_twice(line_, other)
        self.assertEqual([e["reasons"] for e in self.events("new_class")], [["class_made:1101235", "class_is_near:1101234"], ["class_made:1109999"]])
        self.assertEqual(self.told()[0][2], "AutoCount has the new style number 1101235 now. It is nearly the same as 1101234.")
        (self.tmp / "state" / "state.json").unlink()  # the audit knows it too
        self.again(line_, other)
        self.assertEqual(self.events("new_class")[0]["reasons"], ["class_made:1101235", "class_is_near:1101234"])

    def test_dragged_numbers_that_go_in_name_each_other(self):
        self.vendor("UDF_StockSize")
        self.run_twice(*(row(n, ItemClass=f"110123{n}", Desc2="Example Vest", UDF_StockSize=f"Size {n}") for n in (1, 2, 3)))
        self.assertEqual([e["reasons"][1] for e in self.events("new_class")], ["class_is_near:1101232", "class_is_near:1101231", "class_is_near:1101231"])

    def test_a_wrong_digit_in_one_line_of_a_style_is_held_however_the_vendor_numbers(self):
        """The other number has several sizes, or several colours, and the line is one more of them."""
        sizes = [{"ItemClass": "1101234", "UDF_StockSize": size} for size in ("S", "M")]
        colours = [{"ItemClass": "1101234", "UDF_StockColour": colour} for colour in ("Red", "Green")]
        for what, items, line in (("size", sizes, {"UDF_StockSize": "L"}), ("colour", colours, {"UDF_StockColour": "Blue"})):
            for typed in ("1101235", "1101243", "1101224", "110123", "2101234"):
                with self.subTest(what=what, typed=typed):
                    self.setUp()
                    self.vendor("UDF_StockColour")
                    self.vendor("UDF_StockSize", first=70, name="Example Bag")
                    self.there(*items)
                    self.run_twice(row(1, ItemClass=typed, Desc2="Example Vest", **line))
                    self.assertEqual(self.status(1), ("HELD", ["near_class:1101234:" + typed]))

    def test_two_digits_that_changed_places_are_held_however_the_vendor_numbers(self):
        """Its numbers go up by one, so its items show no such pair."""
        self.vendor("UDF_StockColour")
        self.there({"ItemClass": "1101234"})
        self.run_twice(row(1, ItemClass="1101243", Desc2="Example Vest", UDF_StockColour="Another"), row(2, ItemClass="1101235", Desc2="Example Vest", UDF_StockColour="Another"))
        self.assertEqual((self.status(1), self.status(2)), (("HELD", ["near_class:1101234:1101243"]), ("CREATED", [])))

    def test_a_number_that_was_dragged_down_the_sheet_is_held_on_every_line(self):
        """Each line has the next number. The new lines themselves say nothing about how the vendor numbers."""
        self.run_twice(*(row(n, ItemClass=f"110123{n}", Desc2="Example Vest", UDF_StockSize=f"Size {n}") for n in range(1, 7)))
        self.assertEqual(({self.status(n)[0] for n in range(1, 7)}, self.styles()), ({"HELD"}, []))

    def test_all_lines_of_one_new_number_are_held_together(self):
        """Else the first one that goes in brings the number into AutoCount, and the others follow."""
        self.vendor("UDF_StockColour", "UDF_StockSize")
        self.there(*({"ItemClass": "1101234", "UDF_StockSize": size} for size in ("S", "M")))
        new = {"ItemClass": "1101235", "Desc2": "Example Vest"}
        lines = row(1, **new, UDF_StockColour="Another", UDF_StockSize="XXL"), row(2, **new, UDF_StockSize="L")
        self.run_twice(*lines)
        self.assertEqual([self.status(n) for n in (1, 2)], [("HELD", ["near_class:1101234:1101235"])] * 2)
        self.setUp()
        self.vendor("UDF_StockColour", "UDF_StockSize")
        self.there(*({"ItemClass": "1101234", "UDF_StockSize": size} for size in ("S", "M")))
        self.run_twice(lines[0])
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_a_number_with_a_size_that_the_other_one_has_too_is_another_product(self):
        """A mistyped line brings a size that is missing there. A new edition of the product brings all its sizes again."""
        self.vendor()
        self.there(*({"ItemClass": "1101234", "UDF_StockSize": size} for size in ("S", "M")))
        self.run_twice(*(row(n, ItemClass="1101235", Desc2="Example Vest", UDF_StockSize=size) for n, size in enumerate(("S", "M", "L"), start=1)))
        self.assertEqual([self.status(n) for n in (1, 2, 3)], [("CREATED", [])] * 3)

    def test_another_brands_sizes_under_the_same_number_say_nothing(self):
        self.vendor("UDF_StockSize")
        self.there({"ItemClass": "1101234", "UDF_StockSize": "S"}, *({"ItemClass": "1101234", "UDF_StockSize": size, "ItemBrand": "OTHER-BRAND"} for size in ("M", "L")))
        self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockSize="XL"))
        self.assertEqual(self.status(1), ("CREATED", []))

    def sized(self, *sizes: tuple[str, str]) -> None:
        """Three products that AutoCount has under two near numbers each, with these sizes."""
        for n, name in enumerate(("Example Cap", "Example Mug", "Example Bag")):
            for m, several in enumerate(sizes, start=1):
                self.book.conn.execute("INSERT INTO ItemClass VALUES (?)", (f"5506{n}0{m}",))
                for k, size in enumerate(several):
                    self.book.add(row(60 + 10 * n + 4 * m + k, ItemClass=f"5506{n}0{m}", Desc2=name, UDF_StockSize=size))

    def test_numbers_with_several_sizes_each_are_no_proof_and_one_beside_several_is(self):
        """Row 140. Two near numbers with two sizes each look like a mistake in AutoCount itself. A pair is looked at from both sides."""
        for sizes, status in ((("SM", "LX"), "HELD"), (("L", "SM"), "CREATED"), (("SM", "L"), "CREATED")):
            with self.subTest(sizes):
                self.setUp()
                self.sized(*sizes)
                self.there({"ItemClass": "1101234", "UDF_StockSize": "S"})
                self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockSize="L"))
                self.assertEqual(self.status(1)[0], status)

    def test_an_item_with_an_error_in_a_cell_is_no_proof(self):
        for colour, status in (("#REF!", "HELD"), ("Green", "CREATED")):
            with self.subTest(colour):
                self.setUp()
                self.product("UDF_StockColour")
                self.product("UDF_StockColour", first=63, name="Example Mug")
                self.there({"ItemClass": "5509901", "Desc2": "Example Bag", "UDF_StockColour": "Red"}, {"ItemClass": "5509902", "Desc2": "Example Bag", "UDF_StockColour": colour}, {"ItemClass": "1101234"})
                self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockColour="Another"))
                self.assertEqual(self.status(1)[0], status)

    def test_items_without_a_name_are_no_third_product(self):
        self.product("UDF_StockColour")
        self.product("UDF_StockColour", first=63, name="Example Mug")
        self.product("UDF_StockColour", first=66, name="")
        self.there({"ItemClass": "1101234"})
        self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockColour="Another"))
        self.assertEqual(self.status(1)[0], "HELD")

    def test_capitals_and_signs_make_no_other_size_or_colour(self):
        self.vendor()
        self.there(*({"ItemClass": "1101234", "UDF_StockSize": size, "UDF_StockColour": "Dark Blue"} for size in ("S", "M")))
        self.run_twice(row(1, ItemClass="1101235", Desc2="Example Vest", UDF_StockSize="s.", UDF_StockColour="DARK-BLUE"))
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_a_number_that_looks_like_one_of_another_brand_goes_in(self):
        self.near({"ItemClass": "EX-2001", "ItemBrand": "OTHER-BRAND"}, {"ItemClass": "EX2001"}, None)

    def test_another_brands_line_under_the_same_new_number_says_nothing(self):
        self.vendor("UDF_StockSize")
        self.there({"ItemClass": "1101234", "UDF_StockSize": "S"}, *({"ItemClass": "1101234", "UDF_StockSize": size, "ItemBrand": "OTHER-BRAND"} for size in ("M", "L")))
        new = {"ItemClass": "1101235", "Desc2": "Example Vest"}
        self.run_twice(row(1, **new, UDF_StockSize="XL"), row(2, **new, UDF_StockSize="XXL", ItemBrand="OTHER-BRAND"))
        self.assertEqual((self.status(1), self.status(2)[0]), (("CREATED", []), "HELD"))

    def test_an_empty_size_or_colour_holds_nothing_by_itself(self):
        """INT-AUT546-25: and DEFAULT is the same as empty."""
        self.vendor("UDF_StockColour", "UDF_StockSize")
        empty = {"UDF_StockSize": "", "UDF_StockColour": "", "UDF_StockGender": ""}
        self.over["may_be_empty"] = list(empty)
        self.there({"ItemClass": "1101234"}, {"ItemClass": "1109999", "Desc2": "Example Mug", **empty})
        self.run_twice(row(1, ItemClass="1105678", Desc2="Example Vest", **empty), row(2, ItemClass="1105679", Desc2="Example Scarf", **empty),
                       row(3, ItemClass="1109998", Desc2="Example Mug", UDF_StockSize="DEFAULT", UDF_StockColour="default"))
        self.assertEqual([self.status(n)[0] for n in (1, 2, 3)], ["CREATED", "CREATED", "HELD"])

    def test_a_size_or_colour_that_loads_is_waited_for(self):
        self.vendor("UDF_StockColour")
        one, other = (row(n, ItemClass=f"110123{n}", Desc2="Example Vest", UDF_StockColour=f"Colour {n}") for n in (1, 2))
        for heading in ("UDF_StockColour", "UDF_StockSize"):
            with self.subTest(heading):
                self.setUp()
                self.vendor("UDF_StockColour")
                self.run_twice(one, {**other, heading: "Loading..."})
                self.assertEqual((self.status(1), self.bridge.saved), (("WAITING", ["near_class:1101232:1101231"]), []))
                self.again(one, other)
                self.assertEqual((self.status(1), self.events("held")), (("CREATED", []), []))

    def test_a_loading_line_of_an_item_counts_while_its_style_number_is_new(self):
        """Row 130: AutoCount has the item under its old style number, so it cannot say what the new one is."""
        self.book.add(row(1))
        for typed in ("EX2001", "EX-2002"):
            with self.subTest(typed):
                self.known = (row(1, ItemClass="EX-2001", Desc2="Loading..."),)
                self.run_twice(row(2, ItemClass=typed))
                self.assertEqual((self.status(2), self.styles()), (("WAITING", ["near_class:EX-2001:" + typed]), []))

    def test_what_is_empty_could_be_anything(self):
        for there, typed in (({"Desc2": ""}, {}), ({}, {"Desc2": ""}), ({"ItemBrand": ""}, {}), ({}, {"ItemBrand": ""}), ({"UDF_StockGender": ""}, {}), ({}, {"UDF_StockGender": ""})):
            with self.subTest(there=there, typed=typed):
                self.near({"ItemClass": "1101234", **there}, {"ItemClass": "1101235", **typed}, "near_class:1101234:1101235")

    def test_a_style_number_that_no_item_has_counts_when_it_looks_the_same(self):
        self.book.conn.executemany("INSERT INTO ItemClass VALUES (?)", [("EX-9001",), ("EX-7001",)])
        self.run_twice(row(1, ItemClass="EX9001"), row(2, ItemClass="EX-7002"))
        self.assertEqual((self.status(1), self.status(2)[0]), (("HELD", ["near_class:EX-9001:EX9001"]), "CREATED"))

    def test_two_new_ones_that_are_nearly_the_same_name_each_other(self):
        lines = row(1, ItemClass="1101234", Desc2="Example Vest"), row(2, ItemClass="1101243", Desc2="Example Vest")
        self.run_twice(*lines)
        self.assertEqual((self.status(1), self.status(2)), (("HELD", ["near_class:1101243:1101234"]), ("HELD", ["near_class:1101234:1101243"])))
        self.assertEqual(self.line(2)["message"], "Style number 1101243 is new, and nearly the same as 1101234 in row 100 of the sheet.")
        self.assertEqual((self.bridge.saved, len(self.events("held"))), ([], 2))
        corrected = {**lines[1], "ItemClass": "1101234", "UDF_StockSize": "S"}
        self.again(lines[0], corrected)
        self.again(lines[0], corrected)
        self.assertEqual((self.status(1)[0], self.status(2)[0], self.styles()), ("CREATED", "CREATED", ["1101234"]))

    def test_a_right_number_goes_in_once_it_is_added_by_hand(self):
        self.near({"ItemClass": "1101234"}, {"ItemClass": "1101235"}, "near_class:1101234:1101235")
        self.book.conn.execute("INSERT INTO ItemClass VALUES ('1101235')")
        self.again(row(2, ItemClass="1101235", Desc2="Example Jacket"))
        self.assertEqual((self.status(2), self.told()), (("CREATED", []), []))

    def test_a_correction_that_is_nearly_the_same_again_is_told_again(self):
        """Row 126."""
        self.near({"ItemClass": "1101234"}, {"ItemClass": "1101243"}, "near_class:1101234:1101243")
        for _ in range(3):
            self.again(row(2, ItemClass="1101235", Desc2="Example Jacket"))
        self.assertEqual(self.status(2), ("HELD", ["near_class:1101234:1101235"]))
        self.assertEqual([e["message"].split()[2] for e in self.events("held")], ["1101243", "1101235"])

    def test_a_cell_that_loads_lets_no_near_one_in(self):
        """Row 128: it waits, without an email, and after a day it is held."""
        one, other = row(1, ItemClass="1101234", Desc2="Example Vest"), row(2, ItemClass="1101243", Desc2="Example Vest")
        for heading in ("Desc2", "UDF_StockGender", "ItemBrand"):
            for text in ("Loading...", "#REF!"):
                with self.subTest(heading=heading, text=text):
                    self.setUp()
                    self.run_twice(one, {**other, heading: text})
                    reason = "near_class:1101243:1101234"
                    self.assertEqual((self.status(1), self.line(1)["message"]), (("WAITING", [reason]), "Style number 1101234 is new, and nearly the same as 1101243 in row 101 of the sheet."))
                    self.assertEqual((self.bridge.saved, self.events("held")), ([], []))
                    self.later(24 * 60)
                    self.again(one, {**other, heading: text})
                    self.assertEqual((self.status(1), self.bridge.saved), (("HELD", [reason]), []))
                    self.assertEqual([e["item_code"] for e in self.events("held") if e["reasons"] == [reason]], [code(1)])

    def test_a_cell_that_loads_holds_another_product_up_for_one_reading_only(self):
        one, other = row(1, ItemClass="1101234", Desc2="Example Vest"), row(2, ItemClass="1101235", Desc2="Example Trousers")
        self.run_twice(one, {**other, "Desc2": "Loading..."})
        self.assertEqual(self.status(1)[0], "WAITING")
        self.again(one, other)
        self.assertEqual((self.status(1), self.events("held")), (("CREATED", []), []))

    def test_the_lines_own_cell_that_loads_is_waited_for_first(self):
        """It counts as empty too, so the number looks nearly the same as one of another product."""
        one, other = row(1, ItemClass="1101234", Desc2="Example Vest"), row(2, ItemClass="1101235", Desc2="Example Trousers")
        self.run_twice({**one, "Desc2": "Loading..."}, other)
        self.assertEqual((self.status(1), self.events("held")), (("WAITING", ["sheet_error:Desc2"]), []))
        self.again(one, other)
        self.again(one, other)
        self.assertEqual((self.status(1), self.status(2), self.events("held")), (("CREATED", []), ("CREATED", []), []))

    def test_a_certain_near_one_is_named_before_one_that_loads(self):
        self.run_twice(row(1, ItemClass="1101234", Desc2="Example Vest"), row(2, ItemClass="1101233", Desc2="Loading..."), row(3, ItemClass="1101235", Desc2="Example Vest"))
        self.assertEqual(self.status(1), ("HELD", ["near_class:1101235:1101234"]))

    def test_a_loading_line_of_an_item_that_autocount_has_holds_nothing_up(self):
        """AutoCount says what that item is: another product."""
        old = row(1, ItemClass="1101234", Desc2="Example Vest")
        self.book.conn.execute("INSERT INTO ItemClass VALUES ('1101234')")
        self.book.add(old)
        self.known = ({**old, "Desc2": "Loading..."},)
        self.run_twice(row(2, ItemClass="1101235", Desc2="Example Trousers"))
        self.assertEqual(self.status(2), ("CREATED", []))

    def test_autocounts_near_one_is_named_before_the_sheets(self):
        self.near({"ItemClass": "1101239"}, {"ItemClass": "1101234"}, "near_class:1101239:1101234")
        self.again(row(2, ItemClass="1101234", Desc2="Example Jacket"), row(3, ItemClass="1101230", Desc2="Example Jacket"))
        self.assertEqual(self.status(2), ("HELD", ["near_class:1101239:1101234"]))

    def test_capitals_and_signs_make_no_other_brand_or_gender(self):
        self.near({"ItemClass": "1101234", "UDF_StockGender": "M"}, {"ItemClass": "1101235", "UDF_StockGender": "m."}, "near_class:1101234:1101235")
        self.near({"ItemClass": "1101234", "ItemBrand": "OTHER-BRAND"}, {"ItemClass": "1101235", "ItemBrand": "OTHER BRAND"}, "near_class:1101234:1101235")

    def test_an_error_in_a_style_cell_is_no_style_number(self):
        """Neither one to compare with, nor one to ask about."""
        broken = row(1, ItemClass="#REF!", Desc2="Example Vest")
        self.run_twice(broken, row(2, ItemClass="REF1", Desc2="Example Vest"))
        self.assertEqual(self.status(2), ("CREATED", []))
        self.later(24 * 60)
        self.again(broken)
        self.assertEqual(self.status(1), ("HELD", ["sheet_error:ItemClass"]))

    def test_a_hidden_character_in_a_style_number_is_the_only_thing_said(self):
        self.near({"ItemClass": "EX-2001"}, {"ItemClass": "EX-20\u200b01"}, "hidden_character:ItemClass")
        self.near({"ItemClass": "EX-2001"}, {"ItemClass": "TB\u200bC"}, "hidden_character:ItemClass")

    def test_a_word_is_no_style_number(self):
        self.run_twice(*(row(n, ItemClass=text) for n, text in enumerate(("TBC", "-", "Jackets"), start=1)))
        self.assertEqual([self.status(n) for n in (1, 2, 3)], [("HELD", ["class_without_digit:" + text]) for text in ("TBC", "-", "Jackets")])
        self.assertEqual(self.styles(), [])


class ItemSettings(PosterCase):
    """Row 124: what the sheet does not carry is set as the bulk import sets it."""

    def test_both_settings_are_those_of_the_bulk_import(self):
        self.start()
        self.run_twice(row(1))
        self.assertEqual(self.bridge.payload["settings"], {"IsCalcBonusPoint": "F", "AutoUOMConversion": ""})
        self.assertEqual(tuple(self.book.conn.execute("SELECT IsCalcBonusPoint, AutoUOMConversion FROM Item").fetchone()), ("F", None))
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_a_setting_that_autocount_does_not_keep_stops_everything(self):
        self.start()
        for name in ("IsCalcBonusPoint", "AutoUOMConversion"):
            with self.subTest(name):
                self.setUp()
                self.start()
                self.bridge.on = lambda fields, name=name: self.book.add(fields, by=USER, **{"IsCalcBonusPoint": "F", name: "T"}) or {"saved": True}
                self.run_twice(row(1), row(2))
                self.assertEqual((self.status(1), self.status(2)[0]), (("CHECK", ["setting_different:" + name]), "READY"))

    def test_a_setting_that_autocount_does_not_take_is_named(self):
        self.start()
        self.bridge.on = lambda _fields: {"saved": False, "not_taken": ["AutoUOMConversion"], "refusal": None}
        self.run_twice(row(1))
        self.assertEqual(self.status(1), ("HELD", ["not_taken:AutoUOMConversion"]))


class DryRunAndStart(PosterCase):
    def test_a_dry_run_reads_no_password_and_opens_no_autocount(self):
        self.over = {"dry_run": True}
        self.user = "sa"  # would be refused if it were read
        self.run_twice(row(1), row(2, Price="0"))
        self.assertEqual((self.exit, self.sessions, self.bridge.saved), (0, 0, []))
        self.assertEqual((self.status(1), self.status(2)), (("WOULD_CREATE", []), ("HELD", ["zero:Price"])))
        self.assertTrue(self.result()["dry_run"])
        self.assertTrue(all(e["dry_run"] for e in self.events()))

    def test_dry_run_is_the_default(self):
        self.assertTrue(poster.parse_settings({k: v for k, v in settings(self.tmp).items() if k != "dry_run"}).dry_run)
        self.assertTrue(json.loads((ROOT / "autocount-item-poster" / "settings.example.json").read_text(encoding="utf-8"))["dry_run"])

    def test_nothing_is_created_before_the_older_rows_are_listed(self):
        result = self.run_twice(row(1))
        self.assertEqual(([p["code"] for p in result["problems"]], self.bridge.saved), (["older_rows_not_listed"], []))

    def test_older_rows_are_never_created_until_released(self):
        self.put(row(1), row(2))
        self.assertEqual(self.main("older-rows")[1], {"ok": True, "listed_before": 0, "would_list": 2})
        self.assertEqual(self.main("older-rows", "--write")[1], {"ok": True, "listed_before": 0, "listed_now": 2})
        self.later()
        self.run_twice(row(1), row(2), row(3))
        self.assertEqual([self.status(n)[0] for n in (1, 2, 3)], ["OLDER_ROW", "OLDER_ROW", "CREATED"])
        self.assertEqual({e["item_code"] for e in self.events()}, {code(3)})
        release = self.tmp / "release.txt"
        release.write_text(code(2) + "\n" + code(9) + "\n", encoding="utf-8")
        self.assertEqual(self.main("older-rows", "--release", str(release), "--write"), (2, {"ok": False, "error": "release_file_has_other_codes"}))
        release.write_text(code(2) + "\n", encoding="utf-8")
        self.assertEqual(self.main("older-rows", "--release", str(release))[1], {"ok": True, "would_release": 1})
        self.main("run")  # without --write nothing was taken off the list
        self.assertEqual(self.status(2)[0], "OLDER_ROW")
        self.main("older-rows", "--release", str(release), "--write")
        self.later()
        self.run_twice(row(1), row(2))
        self.assertEqual([self.status(n)[0] for n in (1, 2)], ["OLDER_ROW", "CREATED"])

    def test_a_row_that_only_looks_like_an_older_one_is_held_and_told_once(self):
        """Row 61: it may be a new product. Another person must see it: it is not passed over as an older row."""
        self.put({**row(1), "ItemCode": "20 01"}, {**row(2), "ItemCode": "2002"}, {**row(3), "ItemCode": "ab-3"})
        self.main("older-rows", "--write")
        self.later()
        new = {**row(1), "ItemCode": "2001"}, {**row(2), "ItemCode": "02002"}, {**row(3), "ItemCode": "AB-3"}
        self.put(*new)
        self.main("run")
        self.assertEqual([r["status"] for r in self.result()["rows"]], ["WAITING", "WAITING", "OLDER_ROW"])  # settles first; capitals make no other code
        for _ in range(3):
            self.later()
            self.put(*new)
            self.main("run")
        self.assertEqual([(r["status"], r["reasons"]) for r in self.result()["rows"]], [("HELD", ["like_an_older_row"])] * 2 + [("OLDER_ROW", ["older_row"])])
        self.assertEqual([(e["item_code"], e["event"], e["reasons"]) for e in self.events()], [(c, "held", ["like_an_older_row"]) for c in ("2001", "02002")])
        self.assertEqual((self.bridge.saved, self.main("older-rows")[1]), ([], {"ok": True, "listed_before": 3, "would_list": 0}))
        release = self.tmp / "release.txt"  # it is a new product: somebody takes the code off the list, in either spelling
        for spelled in ("02002", "20 01"):
            release.write_text(spelled + "\n", encoding="utf-8")
            self.assertEqual(self.main("older-rows", "--release", str(release), "--write")[1], {"ok": True, "released": 1})
        self.later()
        self.run_twice(*new)
        self.assertEqual(sorted(self.bridge.saved), ["02002", "2001"])

    def test_the_older_row_itself_stays_quiet_beside_its_look_alike(self):
        old, new = {**row(1), "ItemCode": "2002"}, {**row(2), "ItemCode": "02002"}
        self.put(old)
        self.main("older-rows", "--write")
        self.later()
        self.run_twice(old, new)
        self.assertEqual([(r["status"], r["reasons"]) for r in self.result()["rows"]], [("OLDER_ROW", ["older_row"]), ("HELD", ["duplicate_in_sheet", "like_an_older_row"])])
        self.assertEqual([e["item_code"] for e in self.events()], ["02002"])

    def test_the_example_rows_use_codes_that_the_rules_let_through(self):
        for column, odd in (("ItemCategory", "#REF!"), ("ItemClass", " OLD-1"), ("ItemBrand", "\u200bBRAND"), ("ItemType", "0" * 31)):
            with self.subTest(column):
                self.setUp()
                self.book.conn.execute(f"INSERT INTO {column} ({column}) VALUES (?)", (odd,))
                self.main("example-rows", dry_run=True)
                self.main("run", dry_run=True)
                self.later()
                self.main("example-rows", "--again", dry_run=True)
                self.main("run", dry_run=True)
                self.assertEqual(self.result()["counts"], {"WOULD_CREATE": 21, "HELD": 12, "WAITING": 1})

    def test_the_steps_on_the_test_book_work_in_the_order_of_the_runbook(self):
        def again(**over):
            self.main("example-rows", "--again", **over)
            self.main("run", **over)
            return self.result()["counts"]

        self.main("example-rows", dry_run=True)  # step 3
        self.main("run", dry_run=True)
        self.later()
        self.assertEqual(again(dry_run=True), {"WOULD_CREATE": 21, "HELD": 12, "WAITING": 1})
        again()  # step 4
        self.later()
        self.assertEqual(again(), {"CREATED": 21, "HELD": 12, "WAITING": 1})
        self.main("example-rows", "--changed")  # step 4, the changed code
        self.main("run")
        self.later()
        self.assertEqual(again(), {"CREATED": 21, "HELD": 12, "WAITING": 1})
        first, new = self.bridge.saved[0], self.bridge.saved[-1]
        self.assertNotEqual(first, new)
        self.assertEqual(self.result()["rows"][0]["message"], f"The sheet had this item as {first} before. AutoCount still has 0 in stock under it.")
        self.assertTrue(all(ip.ITEM_CODE_RE.match(c) for c in self.book.codes()))  # the probe's clean-up finds them all
        self.later(90)  # step 5, over an hour later
        self.main("run", new_item_class="send")
        self.assertEqual([p["code"] for p in self.result()["problems"]], ["rows_file_too_old"])
        self.assertEqual(again(new_item_class="send"), {"CREATED": 23, "HELD": 10, "WAITING": 1})

    def test_a_list_without_one_good_code_makes_no_example_rows(self):
        self.book.conn.execute("DELETE FROM ItemCategory")
        self.book.conn.execute("INSERT INTO ItemCategory (ItemCategory) VALUES ('#REF!')")
        self.assertEqual(self.main("example-rows"), (2, {"ok": False, "error": "example_rows_no_good_code"}))

    def test_the_example_rows_prove_the_rules_on_the_test_book(self):
        self.assertEqual(self.main("example-rows"), (0, {"ok": True, "rows": 34}))
        self.main("run")
        self.later()
        self.assertEqual(self.main("example-rows", "--again"), (0, {"ok": True, "rows": 34}))
        self.main("run")
        self.assertEqual(self.result()["counts"], {"CREATED": 20, "HELD": 12, "READY": 1, "WAITING": 1})
        self.assertTrue(all(ip.ITEM_CODE_RE.match(c) for c in self.book.codes()))
        self.assertEqual({r.split(":X")[0] for e in self.events("held") for r in e["reasons"]},
                         {"zero:Price", "unknown:ItemGroup", "unknown:ItemClass", "too_long:Description", "rate_not_1", "duplicate_in_sheet", "same_item", "wrong_check_digit"})

    def test_two_example_rows_prove_the_cost_the_blank_and_the_empty_fields(self):
        """Step 4 of the runbook: the blank after the second code is gone, its cost is in cents, and the third item has four empty fields."""
        self.over = {"may_be_empty": ["UDF_StockSize", "UDF_StockColour", "UDF_StockGender", "ItemClass"]}
        self.main("example-rows")
        raw = [r["values"] for r in json.loads((self.tmp / "queue" / "rows" / "item_rows.json").read_text(encoding="utf-8"))["payload"]["rows"]]
        place = {h: n for n, h in enumerate(rows.HEADINGS)}
        self.assertEqual((raw[1][place["ItemCode"]][-1], raw[1][place["Cost"]]), (" ", "41.245"))
        self.main("run")
        self.later()
        self.main("example-rows", "--again")
        self.main("run")
        self.assertEqual(self.result()["counts"], {"CREATED": 20, "HELD": 12, "READY": 1, "WAITING": 1})
        second, third = ({f["field"]: f["autocount"] for f in r["fields"]} for r in self.result()["rows"][1:3])
        self.assertEqual((second["ItemCode"], second["Cost"]), (raw[1][place["ItemCode"]].strip(), "41.25"))
        self.assertEqual({third[h] for h in self.over["may_be_empty"]}, {""})

    def test_example_rows_never_touch_the_live_book_or_another_file(self):
        self.put(row(1))
        self.assertEqual(self.main("example-rows", "--again")[1]["error"], "rows_file_is_not_the_example")
        live = {"book": ap.LIVE_BOOK, "live_ok": True, "state_root": str(self.tmp / "live")}
        self.assertEqual(self.main("example-rows", **live)[1]["error"], "example_rows_test_book_only")
        self.book = self.new_book(database=ap.LIVE_BOOK)
        self.over = live
        self.put()
        self.main("older-rows", "--write")
        self.later()
        self.run_twice({**row(1), "ItemCode": "XBPROBE-20270111101200"})
        self.assertEqual(self.result()["rows"][0]["reasons"], ["example_code"])


class TheRowsFile(PosterCase):
    """The sheet reader's file is taken whole or not at all."""

    def setUp(self):
        super().setUp()
        self.start()

    def problem(self) -> str:
        exit_code, out = self.main("run")
        self.assertEqual((exit_code, len(out["problems"]), self.result()["result"]), (2, 1, "attention"))
        return out["problems"][0]

    def write(self, value) -> None:
        (self.tmp / "queue" / "rows" / "item_rows.json").write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")

    def test_an_old_early_or_earlier_file_is_refused(self):
        self.put(row(1), read_at=self.now - timedelta(minutes=61))
        self.assertEqual(self.problem(), "rows_file_too_old")
        self.put(row(1), read_at=self.now + timedelta(minutes=6))
        self.assertEqual(self.problem(), "rows_file_in_the_future")
        self.put(row(1), read_at=self.now - timedelta(minutes=2))
        self.main("run")
        self.put(row(1), read_at=self.now - timedelta(minutes=3))
        self.assertEqual(self.problem(), "rows_file_went_back")

    def test_a_missing_half_written_or_changed_file_is_refused(self):
        (self.tmp / "queue" / "rows" / "item_rows.json").unlink()
        self.assertEqual(self.problem(), "rows_file_missing")
        good = rows_file([row(1)], self.now)
        self.write(json.dumps(good)[:-40])
        self.assertEqual(self.problem(), "rows_file_unreadable")
        changed = json.loads(json.dumps(good).replace("129.9", "12.99"))
        self.write(changed)
        self.assertEqual(self.problem(), "rows_file_checksum")
        self.put(row(1), scope="all")
        self.assertEqual(self.problem(), "rows_file_scope")

    def test_every_heading_must_be_there_and_no_other(self):
        for headings in (list(rows.HEADINGS[:-1]), [*rows.HEADINGS, "Margin"], [*rows.HEADINGS[:-1], "Price"], [h.lower() for h in rows.HEADINGS]):
            self.put(row(1), headings=headings)
            self.assertEqual(self.problem(), "rows_file_headings")
        for headings in (list(rows.KNOWN_HEADINGS[:-1]), [*rows.KNOWN_HEADINGS, "Price"], [*rows.KNOWN_HEADINGS[:-1], "Price"], "ItemCode"):
            self.put(row(1), known_headings=headings, known=())
            self.assertEqual(self.problem(), "rows_file_headings")

    def test_more_known_rows_than_a_sheet_can_have_refuse_the_file(self):
        self.assertEqual(rows.MAX_ROWS["all"], 100_000)
        with patch.dict(rows.MAX_ROWS, {"all": 2}):
            self.put(known=[row(1), row(2)])
            self.assertEqual(self.main("run")[0], 0)
            self.put(known=[row(1), row(2), row(3)])
            self.assertEqual(self.problem(), "rows_file_too_many_rows")

    def test_values_are_found_by_heading_not_by_place(self):
        turned = list(reversed(rows.HEADINGS))
        self.put(headings=turned, rows=[{"row": 7, "kind": "new", "values": [row(1)[h] for h in turned]}])
        self.main("run")
        self.later()
        self.put(headings=turned, rows=[{"row": 7, "kind": "new", "values": [row(1)[h] for h in turned]}])
        self.main("run")
        self.assertEqual(self.status(1), ("CREATED", []))

    def test_a_row_that_is_not_18_texts_refuses_the_file(self):
        values = [row(1)[h] for h in rows.HEADINGS]
        good = {"row": 1, "kind": "new", "values": values}
        for bad in ({"values": values[:-1]}, {"values": [*values[:-1], 1]}, {"row": 0}, {"row": "1"}, {"note": "x"}):
            self.put(rows=[{**good, **bad}])
            self.assertEqual(self.problem(), "rows_file_row")
        self.put(rows=[{"row": 1, "values": values}])  # no kind
        self.assertEqual(self.problem(), "rows_file_row")
        self.put(rows=[good, good])
        self.assertEqual(self.problem(), "rows_file_row")
        self.put(rows=[{**good, "row": 500}], known=[row(2)])  # the known rows start at 500: one row, twice
        self.assertEqual(self.problem(), "rows_file_row")
        self.put(rows=[{**good, "values": ["", *values[1:]]}])
        self.assertEqual(self.problem(), "rows_file_row_without_code")

    def test_a_kind_of_line_this_version_does_not_know_refuses_the_file(self):
        for kind in ("change", "NEW", "", None, ["new"]):
            self.put(rows=[{"row": 1, "kind": kind, "values": [row(1)[h] for h in rows.HEADINGS]}])
            self.assertEqual(self.problem(), "rows_file_kind")

    def test_the_example_in_the_runbook_is_a_file_this_tool_takes(self):
        text = (ROOT / "docs" / "autocount2-automation" / "item_poster_runbook.md").read_text(encoding="utf-8")
        example = next(block for block in re.findall(r"```json\n(.*?)```", text, re.S) if '"xb.item_rows.v1"' in block)
        path = self.tmp / "example.json"
        path.write_text(example, encoding="utf-8")
        reading = rows.read_rows(path, "new")
        self.assertEqual([r.values for r in reading.rows], [row(1)])
        for reason in rows.REASONS:
            self.assertIn(f"\n| `{reason}`", text, reason)
        for problem in poster.PROBLEMS:
            self.assertIn(f"\n| `{problem}`", text, problem)


class TheResultsFile(PosterCase):
    """What the sheet reader mails from: every event once."""

    def setUp(self):
        super().setUp()
        self.start()

    def cycle(self, *items, **over) -> None:
        """One quarter of an hour: a fresh reading and a run."""
        self.put(*items)
        self.main("run", **over)
        self.later()

    def told(self, n: int = 1) -> list[list[str]]:
        """The reasons of each time code n was told as held."""
        return [e["reasons"] for e in self.events("held") if e["item_code"] == code(n)]

    def test_a_held_row_is_told_once_for_each_reason(self):
        for _ in range(4):
            self.cycle(row(1, Price="0"))
        self.assertEqual([(e["no"], e["event"], e["reasons"], e["copy"]) for e in self.events()], [(1, "held", ["zero:Price"], 1)])
        self.assertIn("Price is 0.", self.events()[0]["message"])
        for item in (row(1, Price="0", Cost="0"), row(1, Cost="0"), row(1, Price="0"), row(1, Price="0", Cost="0")):  # one more reason, then fewer, then back
            for _ in range(2):
                self.cycle(item)
            self.assertEqual(self.status(1)[0], "HELD")
        self.assertEqual(self.told(), [["zero:Price"], ["zero:Price", "zero:Cost"]])

    def test_another_edit_of_a_held_row_tells_nothing_again(self):
        for colour in ("Blue", "Red", "Green"):
            self.cycle(row(1, Price="0", UDF_StockColour=colour, ItemBrand="BRAND-EX"))
            self.assertEqual(self.status(1), ("WAITING", ["seen_once"]))
            self.cycle(row(1, Price="0", UDF_StockColour=colour, ItemBrand="BRAND-EX"))
            self.assertEqual(self.status(1)[0], "HELD")
        self.assertEqual(self.told(), [["zero:Price"]])

    def test_a_passing_bad_reading_tells_nothing_again(self):
        items = [row(n, Price="0") for n in range(1, 4)]
        bad = {"empty": [], "half read": items[:1], "formulas that load": [row(n, Price="Loading...") for n in range(1, 4)]}
        for name, reading in bad.items():
            with self.subTest(name):
                for lines in (items, items, reading, items, items):
                    self.cycle(*lines)
                self.assertEqual([self.told(n) for n in (1, 2, 3)], [[["zero:Price"]]] * 3)

    def test_a_row_filled_in_cell_by_cell_is_told_once(self):
        cells = ["Price", "Cost", "ItemCategory", "UDF_StockColour"]
        self.cycle(row(1, **dict.fromkeys(cells, "")))
        self.later(24 * 60)
        for n in range(len(cells)):
            for _ in range(2):
                self.cycle(row(1, **dict.fromkeys(cells[n:], "")))
        self.assertEqual(len(self.told()), 1)
        for _ in range(2):
            self.cycle(row(1))
        self.assertEqual((self.status(1)[0], len(self.told())), ("CREATED", 1))

    def test_a_row_put_right_and_held_again_for_the_same_reason_is_not_told_again(self):
        """Owner decision INT-AUT546-9: never twice, whatever the row was in between."""
        for name, between in (("ready", {"items": [row(1)], "dry_run": True}), ("no turn yet", {"items": [row(1)], "stop": True}), ("gone from the sheet", {"items": []})):
            with self.subTest(name):
                self.setUp()
                for _ in range(2):
                    self.cycle(row(1, Price="0"))
                self.assertEqual(self.told(), [["zero:Price"]])
                if between.get("stop"):  # a run that writes, and stops before its first save
                    self.put(*between["items"])
                    self.main("run")
                    self.later()
                    self.put(*between["items"])
                    with patch.object(poster.Poster, "_create_ready", side_effect=poster.Stopped):
                        self.main("run")
                    self.assertEqual(self.status(1)[0], "READY")
                    self.later()
                else:
                    for _ in range(2):
                        self.cycle(*between["items"], dry_run=between.get("dry_run", False))
                for _ in range(2):
                    self.cycle(row(1, Price="0"))
                self.assertEqual((self.status(1), self.told()), (("HELD", ["zero:Price"]), [["zero:Price"]]))
                for _ in range(2):  # another reason is news
                    self.cycle(row(1, Price="0", Rate="2"))
                self.assertEqual(self.told(), [["zero:Price"], ["rate_not_1", "zero:Price"]])

    def test_what_was_told_is_forgotten_once_the_item_is_in_autocount(self):
        for name in ("made by this tool", "made by staff"):
            with self.subTest(name):
                self.setUp()
                for _ in range(2):
                    self.cycle(row(1, Price="0"))
                if name == "made by staff":
                    self.book.add(row(1))
                    self.cycle()  # the reader leaves it out by now
                else:
                    for _ in range(2):
                        self.cycle(row(1))
                    self.assertEqual(self.status(1)[0], "CREATED")
                    self.cycle(row(1))
                    self.main("resolve", "--item-code", code(1))
                self.book.drop_item(code(1))
                for _ in range(2):
                    self.cycle(row(1, Price="0"))
                self.assertEqual(self.told(), [["zero:Price"]] * 2)

    def test_two_rows_with_one_code_that_change_places_are_not_told_again(self):
        one, other = row(1, Price="0"), row(1)
        for _ in range(2):
            self.cycle(one, other)
        self.assertEqual(self.told(), [["duplicate_in_sheet", "zero:Price"], ["duplicate_in_sheet"]])
        for _ in range(2):
            self.cycle(other, one)
        self.assertEqual(len(self.told()), 2)
        for _ in range(2):  # a third row with the code is one more line to correct
            self.cycle(other, one, other)
        self.assertEqual([(e["reasons"], e["copy"]) for e in self.events("held")][2:], [(["duplicate_in_sheet"], 3)])

    def test_what_a_dry_run_told_is_told_once_more_by_the_real_runs(self):
        for dry_run in (True, False, True, False):
            for _ in range(2):
                self.cycle(row(1, Price="0"), dry_run=dry_run)
        self.assertEqual([e["dry_run"] for e in self.events("held")], [True, False])

    def test_what_was_told_outlives_the_14_days_of_the_events_and_an_outage(self):
        for days, reading in ((13, True), (15, False), (15, True)):
            with self.subTest(days=days, reading=reading):
                for _ in range(2):
                    self.cycle(row(1, Price="0"))
                self.later(days * 24 * 60)
                if reading:
                    self.put(row(2))
                self.main("run")
                self.later()
                known = {e["no"] for e in self.events()}
                for _ in range(2):
                    self.cycle(row(1, Price="0"))
                self.assertEqual([e for e in self.events("held") if e["no"] not in known], [])

    def test_a_created_item_is_told_once_also_when_the_reader_drops_and_sends_it_again(self):
        self.run_twice(row(1))
        for items in ((row(2),), (row(1), row(2)), (row(1),)):
            self.later()
            self.put(*items)
            self.main("run")
        self.assertEqual([e["item_code"] for e in self.events("created")], [code(1), code(2)])

    def test_a_created_item_carries_every_field_as_written_and_as_read_back(self):
        self.run_twice(row(1), row(2, Price="0"))
        event = self.events("created")[0]
        self.assertEqual(event["fields"], [{"field": h, "sheet": row(1)[h], "autocount": row(1)[h], "before": None} for h in rows.HEADINGS])
        self.assertEqual((event["kind"], event["row"], event["description"], self.line(1)["fields"]), ("new", 100, GOOD["Description"], event["fields"]))
        self.assertEqual((self.line(2)["fields"], self.events("held")[0]["fields"]), ([], []))

    def test_a_dry_run_lists_what_it_would_write(self):
        self.run_twice(row(1), dry_run=True)
        self.assertEqual([(f["field"], f["sheet"], f["autocount"]) for f in self.line(1)["fields"]], [(h, row(1)[h], None) for h in rows.HEADINGS])

    def test_losing_the_memory_tells_the_items_of_the_last_14_days_again_and_no_older(self):
        self.run_twice(row(1))
        self.later(15 * 24 * 60)
        self.run_twice(row(2))
        (self.tmp / "state" / "state.json").unlink()
        self.later()
        self.put()
        self.main("run")
        self.assertEqual([e["item_code"] for e in self.events("created")], [code(2)])

    def test_a_problem_is_told_once_until_it_is_gone(self):
        self.put(row(1), read_at=self.now - timedelta(hours=2))
        for _ in range(3):
            self.main("run")
            self.later()
        self.assertEqual([e["reasons"] for e in self.events("problem")], [["rows_file_too_old"]])
        self.put(row(1))
        self.main("run")
        self.later(120)
        self.main("run")
        self.assertEqual(len(self.events("problem")), 2)

    def test_events_are_kept_14_days(self):
        self.run_twice(row(1, Price="0"))
        self.later(15 * 24 * 60)
        self.put(row(1, Price="0"))
        self.main("run")
        self.assertEqual(self.events(), [])

    def test_a_results_file_that_cannot_be_written_is_a_problem_and_loses_nothing(self):
        self.put(row(1))
        self.main("run")
        self.later()
        self.put(row(1))
        folder = self.tmp / "queue" / "results" / "item_results.json"
        folder.unlink()
        folder.mkdir()
        self.assertEqual(self.main("run")[1]["problems"], ["results_not_written"])
        folder.rmdir()
        self.later()
        self.put(row(1))
        self.main("run")
        self.assertEqual([e["item_code"] for e in self.events("created")], [code(1)])

    def test_the_screen_shows_no_item(self):
        self.run_twice(row(1), row(2, Price="0"))
        for private in (code(1), code(2), "Example Jacket", "129.9", USER):
            self.assertNotIn(private, self.text)


class TheStatusFile(PosterCase):
    """What the daily health check reads: how the last run ended, in codes. The results hold cost prices, so it never opens those."""

    def setUp(self):
        super().setUp()
        self.start()

    def shown(self) -> dict:
        return json.loads((self.tmp / "queue" / "status" / "last_run_status.json").read_text(encoding="ascii"))

    def test_every_run_says_how_it_ended(self):
        self.run_twice(row(1))
        good = self.shown()
        self.assertEqual(good, {"schema": "xb.item_poster.status.v1", "finished_at": self.now.isoformat(timespec="seconds"), "book_live": False,
                                "dry_run": False, "result": "ok", "code": None})
        example = json.loads((ROOT / "tests" / "fixtures" / "item_poster_status.fake.fixture").read_text(encoding="utf-8"))
        self.assertEqual(list(example), list(good))  # the health check's tests judge this same example
        self.later(60)  # the sheet reader stands still
        self.assertEqual(self.main("run")[0], 2)
        self.assertEqual((self.shown()["result"], self.shown()["code"], self.shown()["finished_at"]),
                         ("attention", "rows_file_too_old", self.now.isoformat(timespec="seconds")))
        (self.tmp / "state" / "STOP").touch()
        self.assertEqual(self.main("run")[0], 3)
        self.assertEqual((self.shown()["result"], self.shown()["code"]), ("stopped", None))

    def test_it_holds_codes_only(self):
        self.run_twice(row(1), row(2, Price="0"))
        text = (self.tmp / "queue" / "status" / "last_run_status.json").read_text(encoding="ascii")
        for value in (code(1), code(2), row(1)["Description"], "HELD"):
            self.assertNotIn(value, text)

    def test_a_code_in_no_known_form_is_called_unknown(self):
        with patch.object(poster.Poster, "_judge", side_effect=ap.PosterError("Login failed for 'someone'")):
            self.assertEqual(self.main("run")[0], 2)
        self.assertEqual((self.shown()["result"], self.shown()["code"]), ("attention", "unknown"))

    def test_a_results_file_that_was_not_written_shows_in_the_status(self):
        (self.tmp / "queue" / "results" / "item_results.json").mkdir()
        self.put(row(1))
        self.main("run")
        self.assertEqual((self.shown()["result"], self.shown()["code"]), ("attention", "results_not_written"))

    def test_a_status_that_cannot_be_written_is_a_problem_of_the_run(self):
        (self.tmp / "queue" / "status" / "last_run_status.json").mkdir()
        self.put(row(1))
        self.assertEqual(self.main("run")[1]["problems"], ["status_not_written"])
        self.assertEqual(self.status(1), ("WAITING", ["seen_once"]))  # the results are there all the same


class Compare(PosterCase):
    """What the tool would have written, beside what AutoCount holds. Reads only."""

    def test_every_field_of_the_items_made_since_then_is_compared(self):
        since = datetime(2026, 8, 1, tzinfo=SGT)
        self.book.add(row(1))
        self.book.add(row(2), Cost="60", LeadTime=None, IsCalcBonusPoint="T")
        self.book.add(row(3), at=since - timedelta(days=1), Cost="1")
        self.book.add(row(4))
        before = self.book.conn.total_changes
        self.put(row(1), row(2, Price="0"), row(3), row(5), name="all.json", scope="all")
        exit_code, out = self.main("compare", "--rows", str(self.tmp / "queue" / "rows" / "all.json"), "--since", "2026-08-01")
        self.assertEqual(exit_code, 0, out)
        details = json.loads((self.tmp / "state" / out.pop("details_file")).read_text(encoding="utf-8"))
        self.assertEqual(out, {"ok": True, "items": 3, "in_sheet": 2, "all_fields_equal": 1, "differs_by_field": {"LeadTime": 1, "Price": 1, "Cost": 1},
                               "rules_would_hold": {"zero:Price": 1}})
        self.assertEqual(details["not_in_sheet"], [code(4)])
        self.assertEqual(details["items"][0]["differs"][-1], {"field": "Cost", "sheet": "61.25", "autocount": "60", "before": None})
        self.assertEqual(details["columns_the_sheet_does_not_carry"]["IsCalcBonusPoint"], {"(empty)": 2, "T": 1})
        self.assertEqual((self.book.conn.total_changes, self.sessions), (before, 0))
        self.assertNotIn(code(2), self.text)

    def test_a_cost_with_more_decimals_and_a_blank_after_a_code_are_no_difference(self):
        """Rows 134 and 135. A cost that is no number stays as it is."""
        for n, holds in enumerate(("61.25", "61.24", "61.25"), start=1):
            self.book.add(row(n), Cost=holds)
        self.put({**row(1, Cost="61.24995"), "ItemCode": code(1) + " "}, row(2, Cost="61.245"), row(3, Cost="#REF!"), name="all.json", scope="all")
        _exit, out = self.main("compare", "--rows", str(self.tmp / "queue" / "rows" / "all.json"), "--since", "2026-08-01")
        self.assertEqual((out["in_sheet"], out["all_fields_equal"], out["differs_by_field"], out["rules_would_hold"]), (3, 1, {"Cost": 2}, {"sheet_error:Cost": 1}))

    def test_the_options_are_checked(self):
        for args, error in ((("compare", "--rows", "x"), "since_invalid"), (("compare", "--since", "2026-08-01"), "option_missing"), (("resolve",), "option_missing"),
                            (("check-rights", "--user", "sa"), "user_invalid")):
            self.assertEqual(self.main(*args), (1, {"ok": False, "error": error}))
        self.assertEqual(self.main("resolve", "--item-code", code(1))[1]["error"], "item_code_not_waiting")


class SettingsAndSource(PosterCase):
    def test_unsafe_settings_are_refused(self):
        cases = (({"book": "AED_OTHER"}, "settings_book_not_allowed"), ({"book": ap.LIVE_BOOK}, "settings_live_book_needs_live_ok"),
                 ({"live_ok": True}, "settings_live_ok_only_for_live_book"), ({"extra": 1}, "settings_keys_invalid"), ({"max_new_items_per_run": 101}, "settings_max_new_items_per_run_invalid"),
                 ({"settle_minutes": 0}, "settings_settle_minutes_invalid"), ({"may_be_empty": ["Price"]}, "settings_may_be_empty_invalid"),
                 # AutoCount fills these in by itself when they are empty: a value nobody chose.
                 *(({"may_be_empty": [h]}, "settings_may_be_empty_invalid") for h in ("ItemGroup", "ItemType", "UOM")),
                 ({"new_item_class": "yes"}, "settings_new_item_class_invalid"), ({"ac2": {"assembly_pins": {}}}, "settings_ac2_assembly_pins_required"),
                 ({"ac2": {"expected_rights": []}}, "settings_ac2_expected_rights_required"), ({"dry_run": "no"}, "settings_dry_run_invalid"))
        for over, error in cases:
            with self.subTest(error):
                self.assertEqual(self.main("run", **over), (1, {"ok": False, "error": error}))

    def test_the_example_settings_let_an_empty_size_colour_gender_or_style_number_in(self):
        """INT-AUT546-25. And the right to add a style number is not among the expected ones: AutoCount asks for none (row 133)."""
        example = json.loads((ROOT / "autocount-item-poster" / "settings.example.json").read_text(encoding="utf-8"))
        self.assertEqual(example["ac2"]["expected_rights"], ["STK_ITEM_NEW"])
        self.start()
        empty = dict.fromkeys(("UDF_StockSize", "UDF_StockColour", "UDF_StockGender", "ItemClass"), "")
        for send in ("hold", "send"):
            self.run_twice(row(1, **empty), row(2, **{**empty, "ItemGroup": ""}), may_be_empty=example["may_be_empty"], new_item_class=send)
            self.assertEqual((self.status(1), self.status(2), self.bridge.saved), (("CREATED", []), ("WAITING", ["empty:ItemGroup"]), [code(1)]))

    def test_check_commands(self):
        self.assertEqual(self.main("check-config")[1]["max_new_items_per_run"], 20)
        self.assertEqual(self.main("check-schema"), (0, {"ok": True, "missing_columns": []}))
        self.assertTrue(self.main("check-rights", "--user", USER)[1]["ok"])
        self.book = self.new_book(rights=(*RIGHTS, "STK_ITEM_EDIT"))
        self.assertEqual(self.main("check-rights", "--user", USER)[1]["extra"], ["STK_ITEM_EDIT"])
        (self.tmp / "queue" / "status").rmdir()
        self.assertEqual(self.main("check-config")[1]["error"], "status_folder_missing")
        (self.tmp / "queue" / "results").rmdir()
        self.assertEqual(self.main("check-config")[1]["error"], "results_folder_missing")

    def test_a_missing_column_stops_the_run(self):
        self.book = self.new_book(drop=("Item.LeadTime",))
        self.assertEqual(self.main("run")[1]["problems"], ["columns_missing"])

    def test_the_wrong_book_or_sa_behind_the_connection_is_refused(self):
        for kw, error in (({"database": ap.LIVE_BOOK}, "sql_book_identity_mismatch"), ({"login": "sa"}, "sql_identity_sa_refused"), ({"sysadmin": 1}, "sql_identity_privileged")):
            self.book = self.new_book(**kw)
            self.assertEqual(self.main("run")[1]["problems"], [error])

    def test_every_sql_text_only_reads(self):
        for name, text in poster.ItemReader.texts.items():
            with self.subTest(name):
                ap.assert_read_only(text)
        source = (ROOT / "autocount-item-poster" / "xb_item_poster.py").read_text(encoding="utf-8")
        self.assertNotRegex(source, r"\.execute\(")


if __name__ == "__main__":
    unittest.main()
