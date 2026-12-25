"""Offline tests for the width of a phone table's name column (dashboards/hub/hub_fit.js, #292 row 130). Made-up widths only."""

import json
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRIVER = "const F = require(process.argv[1]); process.stdout.write(JSON.stringify(F.nameWidth(JSON.parse(process.argv[2]), +process.argv[3], +process.argv[4], +process.argv[5])));"


def name_width(widths, at, room, held=0):
    p = subprocess.run(["node", "-e", DRIVER, str(ROOT / "dashboards" / "hub" / "hub_fit.js"), json.dumps(widths), str(at), str(room), str(held)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    if p.returncode:
        raise AssertionError("node failed: " + p.stderr[-2000:])
    return json.loads(p.stdout)


class NameColumn(unittest.TestCase):
    def test_the_name_takes_the_room_left_so_the_last_figure_in_view_is_whole(self):
        self.assertEqual(name_width([104, 90, 100, 80], 0, 324), 134)   # 134 + 90 + 100 = 324; the 80 waits for a swipe

    def test_a_number_column_before_the_name_and_hidden_columns_keep_their_width(self):
        self.assertEqual(name_width([40, 120, 0, 70, 0, 110], 1, 324), 214)

    def test_a_last_column_that_stays_at_the_right_edge_covers_no_figure(self):
        self.assertEqual(name_width([104, 47, 66, 93, 90], 0, 324, held=90), 121)   # 121 + 47 + 66 + the 90 that stays = 324

    def test_with_no_room_for_one_figure_the_name_keeps_its_usual_width(self):
        self.assertIsNone(name_width([104, 260, 90], 0, 324))
        self.assertIsNone(name_width([104, 0, 260], 0, 324))


if __name__ == "__main__":
    unittest.main()
