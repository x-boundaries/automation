"""Fake statement files with the shapes the portal serves: PDF summary, Excel breakdown.

Synthetic only: no real account, order, address or amount.
"""

from __future__ import annotations

import io
import zipfile


def fake_pdf(tag: str = "2026-11") -> bytes:
    body = (
        b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
        b"% fake statement summary " + tag.encode("ascii") + b"\n"
        b"trailer\n<< /Root 1 0 R >>\n%%EOF\n"
    )
    return body


def fake_xlsx(tag: str = "2026-11", macros: bool = False) -> bytes:
    entries = [
        ("[Content_Types].xml", b"<Types/>"),
        ("xl/workbook.xml", b"<workbook/>"),
        ("xl/worksheets/sheet1.xml", f"<sheetData><row><c>fake {tag}</c></row></sheetData>".encode("ascii")),
    ]
    if macros:
        entries.append(("xl/vbaProject.bin", b"\x00" * 16))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries:
            # A fixed timestamp, so the same tag always gives the same bytes.
            archive.writestr(zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0)), data)
    return buffer.getvalue()


def fake_xls(tag: str = "2026-11") -> bytes:
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
    return header + tag.encode("ascii") + b"\x00" * (1536 - len(header) - len(tag))


def fake_html() -> bytes:
    return b"<!doctype html><html><body>Session expired</body></html>"
