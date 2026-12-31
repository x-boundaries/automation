"""The one rule for whether a code can be a barcode and whether its last digit fits (#546).

Used by the check of supplier orders (order_paste_list.py) and by the item poster (autocount-item-poster/xb_item_rows.py).
"""

import re

# UPC-A, EAN-13 and ITF-14. Shorter numbers are not judged: suppliers use them for codes of their own.
BARCODE_RE = re.compile(r"\A[0-9]{12,14}\Z")


def check_digit_ok(digits):
    """Whether the last digit of an EAN or UPC barcode fits the others. Zeros in front make no difference."""
    return sum(int(d) * (3 if n % 2 else 1) for n, d in enumerate(reversed(digits))) % 10 == 0


def is_barcode(code):
    """A whole barcode with a right check digit."""
    return BARCODE_RE.match(code) is not None and check_digit_ok(code)


def wrong_check_digit(code):
    """As long as a barcode and all digits, and the last digit does not fit: a digit was typed wrong."""
    return BARCODE_RE.match(code) is not None and not check_digit_ok(code)
