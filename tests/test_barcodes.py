"""The one rule for barcodes (#546): which codes are judged, and whether the last digit fits. Made-up codes only."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import barcodes  # noqa: E402


class Barcodes(unittest.TestCase):
    def test_right_and_wrong_check_digits(self):
        for good in ("200000000004", "2000000000015", "4006381333931", "20000000000011"):
            for digit in "0123456789":
                code = good[:-1] + digit
                with self.subTest(code):
                    self.assertEqual((barcodes.is_barcode(code), barcodes.wrong_check_digit(code)), (code == good, code != good))

    def test_a_zero_in_front_makes_no_difference(self):
        self.assertTrue(barcodes.is_barcode("0200000000004"))

    def test_what_is_no_barcode_is_neither_right_nor_wrong(self):
        for code in ("", "AB-1", "12345678", "20000000001", "200000000000011", "2000000 00001", "2000000000015\n", "\u0662000000000015"):
            with self.subTest(code):
                self.assertEqual((barcodes.is_barcode(code), barcodes.wrong_check_digit(code)), (False, False))


if __name__ == "__main__":
    unittest.main()
