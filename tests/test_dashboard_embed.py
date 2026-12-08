"""Offline tests for scripts/dashboard_embed.py, which inlines shared dashboard parts into a page source.

Each test builds a throwaway repository root and page in a temp folder (fake content only) and runs
the real script as a subprocess, the way a builder runs it. One test also embeds the real shared
files from this repository.
"""

import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "dashboard_embed.py"

JS = "/* fake shared module */\nvar fake = 1;\n"
CSS = ".fake { color: var(--ink); }\n"


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Embed(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / "repo"
        (self.repo / "dashboards" / "shared").mkdir(parents=True)
        self.write("dashboards/shared/part.js", JS)
        self.write("dashboards/shared/part.css", CSS)
        self.page = self.tmp / "page.html"

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode("utf-8"))

    def run_script(self, *args, page_text=None, root=True):
        if page_text is not None:
            self.page.write_bytes(page_text.encode("utf-8"))
        cmd = [sys.executable, str(SCRIPT), *args]
        if root:
            cmd += ["--root", str(self.repo)]
        return subprocess.run(cmd, capture_output=True, text=True, timeout=60)

    def page_text(self):
        return self.page.read_bytes().decode("utf-8")

    def test_placeholders_become_marked_blocks(self):
        src = ("<html><head>\n  <!-- EMBED dashboards/shared/part.css -->\n</head><body>\n"
               "<!-- EMBED dashboards/shared/part.js -->\n<p>page</p>\n</body></html>\n")
        r = self.run_script(str(self.page), page_text=src)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.page_text()
        self.assertIn("  <style>\n/* BEGIN dashboards/shared/part.css sha256 " + sha(CSS) + " */\n" + CSS +
                      "/* END dashboards/shared/part.css */\n  </style>\n", out)
        self.assertIn("<script>\n// BEGIN dashboards/shared/part.js sha256 " + sha(JS) + "\n" + JS +
                      "// END dashboards/shared/part.js\n</script>\n<p>page</p>", out)
        self.assertNotIn("EMBED", out)
        self.assertIn("inserted: dashboards/shared/part.js sha256 " + sha(JS), r.stdout)
        self.assertNotIn("page", r.stdout.replace("dashboards", ""), "the page text is never printed")
        # Running again changes nothing.
        before = self.page.read_bytes()
        r2 = self.run_script(str(self.page))
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(self.page.read_bytes(), before)
        self.assertIn("unchanged: dashboards/shared/part.css", r2.stdout)
        self.assertEqual(self.run_script("--check", str(self.page)).returncode, 0)

    def test_stale_block_is_refreshed_and_check_names_it(self):
        old = "var fake = 0;\n"
        src = ("<script>\n// BEGIN dashboards/shared/part.js sha256 " + sha(old) + "\n" + old +
               "// END dashboards/shared/part.js\n</script>\n")
        r = self.run_script("--check", str(self.page), page_text=src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("stale: dashboards/shared/part.js sha256 " + sha(JS), r.stdout)
        self.assertEqual(self.page_text(), src, "--check writes nothing")
        r = self.run_script(str(self.page))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("updated: dashboards/shared/part.js", r.stdout)
        self.assertEqual(self.page_text(), "<script>\n// BEGIN dashboards/shared/part.js sha256 " + sha(JS) + "\n" + JS +
                         "// END dashboards/shared/part.js\n</script>\n")
        self.assertIn("current: dashboards/shared/part.js", self.run_script("--check", str(self.page)).stdout)

    def test_a_block_edited_by_hand_is_stale_even_with_the_right_sha(self):
        src = ("<script>\n// BEGIN dashboards/shared/part.js sha256 " + sha(JS) + "\n" + JS + "var hand = 2;\n"
               "// END dashboards/shared/part.js\n</script>\n")
        r = self.run_script("--check", str(self.page), page_text=src)
        self.assertEqual(r.returncode, 1)
        self.assertIn("stale:", r.stdout)

    def test_unfilled_placeholder_fails_the_check(self):
        r = self.run_script("--check", str(self.page), page_text="<!-- EMBED dashboards/shared/part.js -->\n")
        self.assertEqual(r.returncode, 1)
        self.assertIn("stale (placeholder not filled): dashboards/shared/part.js", r.stdout)

    def test_out_leaves_the_source_page_alone(self):
        src = "<!-- EMBED dashboards/shared/part.css -->\n"
        out = self.tmp / "built.html"
        r = self.run_script(str(self.page), "--out", str(out), page_text=src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.page_text(), src)
        self.assertIn("/* BEGIN dashboards/shared/part.css", out.read_text(encoding="utf-8"))

    def test_crlf_page_keeps_its_line_endings(self):
        src = "<p>a</p>\r\n<!-- EMBED dashboards/shared/part.js -->\r\n<p>b</p>\r\n"
        r = self.run_script(str(self.page), page_text=src)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.page_text()
        self.assertNotIn("\n", out.replace("\r\n", ""), "no bare LF in a CRLF page")
        self.assertIn("// BEGIN dashboards/shared/part.js sha256 " + sha(JS) + "\r\n", out)
        self.assertEqual(self.run_script("--check", str(self.page)).returncode, 0)
        self.assertEqual(self.run_script(str(self.page)).stdout.split(":")[0], "unchanged")

    def test_crlf_checkout_of_a_shared_file_embeds_the_git_lf_bytes(self):
        # A Windows checkout with autocrlf holds CRLF copies; git stores LF. Both record the LF sha.
        self.write("dashboards/shared/part.js", JS.replace("\n", "\r\n"))
        r = self.run_script(str(self.page), page_text="<!-- EMBED dashboards/shared/part.js -->\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("// BEGIN dashboards/shared/part.js sha256 " + sha(JS) + "\n" + JS + "// END", self.page_text())
        self.write("dashboards/shared/part.js", JS)
        self.assertEqual(self.run_script("--check", str(self.page)).returncode, 0, "same block for the LF checkout")

    def test_existing_desk_marker_format_is_understood(self):
        # The Sales Margin Desk page already embeds top_sellers.js with this exact marker style.
        mod = "/* fake top sellers */\n"
        self.write("dashboards/sales_margin_desk/top_sellers.js", mod)
        src = ('<script id="topSellersLib">\n// BEGIN dashboards/sales_margin_desk/top_sellers.js sha256 ' + "0" * 64 +
               "\nold\n// END dashboards/sales_margin_desk/top_sellers.js\n</script>\n")
        r = self.run_script(str(self.page), page_text=src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.page_text(), '<script id="topSellersLib">\n// BEGIN dashboards/sales_margin_desk/top_sellers.js sha256 ' +
                         sha(mod) + "\n" + mod + "// END dashboards/sales_margin_desk/top_sellers.js\n</script>\n")

    def test_refusals_write_nothing(self):
        cases = {
            "<!-- EMBED ../secret.js -->\n": "not a plain repository path",
            "<!-- EMBED dashboards/shared/missing.js -->\n": "no such file",
            "<!-- EMBED dashboards/shared/part.py -->\n": "only .js, .css",
            "// BEGIN dashboards/shared/part.js sha256 abc\nx\n": "without a matching END",
            "// END dashboards/shared/part.js\n": "END marker without a BEGIN",
            ("// BEGIN dashboards/shared/part.js sha256 x\n// END dashboards/shared/part.js\n"
             "// BEGIN dashboards/shared/part.js sha256 x\n// END dashboards/shared/part.js\n"): "more than once",
            ("// BEGIN dashboards/shared/part.js sha256 x\n// END dashboards/shared/part.js\n"
             "<!-- EMBED dashboards/shared/part.js -->\n"): "already embedded",
            "<p>no markers</p>\n": "nothing written",
        }
        for src, why in cases.items():
            with self.subTest(why=why):
                r = self.run_script(str(self.page), page_text=src)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(why, r.stderr)
                self.assertEqual(self.page_text(), src)

    def test_files_that_cannot_be_inlined_safely_are_refused(self):
        bad = {
            "dashboards/shared/closer.js": ("var s = '</script>';\n", "closing </script>"),
            "dashboards/shared/closer.css": ("/* </STYLE> */\n", "closing </style>"),
            "dashboards/shared/stray.js": ("var a;\rvar b;\n", "stray CR"),
            "dashboards/shared/nonl.js": ("var a;", "end with a newline"),
            "dashboards/shared/marker.js": ("// BEGIN x.js sha256 y\n", "embed marker"),
        }
        for rel, (text, why) in bad.items():
            with self.subTest(rel=rel):
                self.write(rel, text)
                src = "<!-- EMBED " + rel + " -->\n"
                r = self.run_script(str(self.page), page_text=src)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(why, r.stderr)
                self.assertEqual(self.page_text(), src)

    def test_real_shared_files_embed_byte_for_byte(self):
        src = "<!-- EMBED dashboards/shared/xb_dash_top.css -->\n<!-- EMBED dashboards/shared/xb_dash_top.js -->\n"
        r = self.run_script(str(self.page), page_text=src, root=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = self.page_text()
        for rel in ("dashboards/shared/xb_dash_top.css", "dashboards/shared/xb_dash_top.js"):
            text = (ROOT / rel).read_bytes().decode("utf-8").replace("\r\n", "\n")
            self.assertIn(text, out)
            self.assertIn(rel + " sha256 " + sha(text), out)
        self.assertEqual(self.run_script("--check", str(self.page), root=False).returncode, 0)


if __name__ == "__main__":
    unittest.main()
