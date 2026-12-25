"""Small .xlsx writer for the sales margin workbooks (standard library only).

The AutoCount VM runs its exporters with the Python standard library only, so the sales
margin builder writes its Excel files with this module instead of a third-party package.
It supports what the finance workbooks need and nothing more:

- text, numbers, dates and formulas (a formula is written with its cached value, so a reader
  that does not recalculate still sees the figure; Excel recalculates on open);
- bold, italic, font size and colour, a solid fill, thin borders, wrap and number formats;
- column widths;
- several sheets, the first one active.

Output is deterministic: the same cells give the same bytes (fixed zip timestamps), so a
caller can tell whether a workbook really changed by its hash.
"""

import zipfile
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from xml.sax.saxutils import escape

_EXCEL_EPOCH = datetime(1899, 12, 30)
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)


@dataclass(frozen=True)
class Style:
    bold: bool = False
    italic: bool = False
    size: float = 11
    color: str = ""  # RRGGBB, empty = automatic
    fill: str = ""  # RRGGBB solid fill, empty = none
    border: bool = False  # thin border on all four sides
    number_format: str = "General"
    wrap: bool = False


@dataclass(frozen=True)
class Formula:
    """A formula (without the leading '=') and the value it evaluates to."""

    text: str
    cached: object = None


def column_letter(index):
    """1 -> A, 27 -> AA."""
    if index < 1:
        raise ValueError(f"column index must be >= 1, got {index}")
    letters = ""
    while index:
        index, rem = divmod(index - 1, 26)
        letters = chr(65 + rem) + letters
    return letters


def excel_serial(value):
    if isinstance(value, datetime):
        delta = value - _EXCEL_EPOCH
    else:
        delta = datetime(value.year, value.month, value.day) - _EXCEL_EPOCH
    return delta.days + delta.seconds / 86400


def _number_text(value):
    if isinstance(value, bool):
        raise TypeError("booleans are not supported")
    if isinstance(value, Decimal):
        text = format(value, "f")
    elif isinstance(value, int):
        text = str(value)
    else:
        text = repr(float(value))
    if text in ("nan", "inf", "-inf"):
        raise ValueError(f"cannot write {text} to a workbook")
    return text


class Sheet:
    def __init__(self, name):
        if not name or len(name) > 31 or any(ch in name for ch in "[]:*?/\\"):
            raise ValueError(f"invalid sheet name: {name!r}")
        self.name = name
        self._cells = {}
        self._widths = {}

    def set(self, row, col, value, style=None):
        if row < 1 or col < 1:
            raise ValueError("rows and columns start at 1")
        self._cells[(row, col)] = (value, style or Style())

    def width(self, col, width):
        self._widths[col] = width

    @property
    def max_row(self):
        return max((r for r, _ in self._cells), default=0)

    def _xml(self, style_index):
        out = [
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        ]
        if self._widths:
            out.append("<cols>")
            for col in sorted(self._widths):
                out.append(f'<col min="{col}" max="{col}" width="{self._widths[col]}" customWidth="1"/>')
            out.append("</cols>")
        out.append("<sheetData>")
        rows = {}
        for (r, c), cell in self._cells.items():
            rows.setdefault(r, []).append((c, cell))
        for r in sorted(rows):
            out.append(f'<row r="{r}">')
            for c, (value, style) in sorted(rows[r], key=lambda item: item[0]):
                out.append(self._cell_xml(f"{column_letter(c)}{r}", value, style_index(style)))
            out.append("</row>")
        out.append("</sheetData></worksheet>")
        return "".join(out)

    @staticmethod
    def _cell_xml(ref, value, s):
        if value is None:
            return f'<c r="{ref}" s="{s}"/>'
        if isinstance(value, Formula):
            cached = value.cached
            f = f"<f>{escape(value.text)}</f>"
            if cached is None:
                return f'<c r="{ref}" s="{s}">{f}</c>'
            if isinstance(cached, str):
                return f'<c r="{ref}" s="{s}" t="str">{f}<v>{escape(cached)}</v></c>'
            return f'<c r="{ref}" s="{s}">{f}<v>{_number_text(cached)}</v></c>'
        if isinstance(value, str):
            return f'<c r="{ref}" s="{s}" t="inlineStr"><is><t xml:space="preserve">{escape(value)}</t></is></c>'
        if isinstance(value, (datetime, date)):
            return f'<c r="{ref}" s="{s}"><v>{_number_text(excel_serial(value))}</v></c>'
        return f'<c r="{ref}" s="{s}"><v>{_number_text(value)}</v></c>'


class Workbook:
    def __init__(self):
        self.sheets = []

    def add_sheet(self, name):
        if any(sheet.name == name for sheet in self.sheets):
            raise ValueError(f"duplicate sheet name: {name}")
        sheet = Sheet(name)
        self.sheets.append(sheet)
        return sheet

    def save(self, path):
        if not self.sheets:
            raise ValueError("a workbook needs at least one sheet")
        styles = _StyleTable()
        sheet_xml = [sheet._xml(styles.index) for sheet in self.sheets]
        files = {
            "[Content_Types].xml": self._content_types(),
            "_rels/.rels": (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                "</Relationships>"
            ),
            "xl/workbook.xml": self._workbook_xml(),
            "xl/_rels/workbook.xml.rels": self._workbook_rels(),
            "xl/styles.xml": styles.xml(),
        }
        for i, xml in enumerate(sheet_xml, 1):
            files[f"xl/worksheets/sheet{i}.xml"] = xml
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, text in files.items():
                info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, text.encode("utf-8"))

    def _content_types(self):
        parts = "".join(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for i in range(1, len(self.sheets) + 1)
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            f"{parts}</Types>"
        )

    def _workbook_xml(self):
        sheets = "".join(
            f'<sheet name="{escape(sheet.name, {chr(34): "&quot;"})}" sheetId="{i}" r:id="rId{i}"/>'
            for i, sheet in enumerate(self.sheets, 1)
        )
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<bookViews><workbookView activeTab="0"/></bookViews>'
            f"<sheets>{sheets}</sheets>"
            '<calcPr calcId="191029" fullCalcOnLoad="1"/></workbook>'
        )

    def _workbook_rels(self):
        rels = "".join(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
            for i in range(1, len(self.sheets) + 1)
        )
        n = len(self.sheets) + 1
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f'{rels}<Relationship Id="rId{n}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
            "</Relationships>"
        )


class _StyleTable:
    """Collects the distinct styles of one save and writes styles.xml."""

    _BUILTIN_FORMATS = {"General": 0, "0": 1, "0.00": 2, "#,##0": 3, "#,##0.00": 4, "0%": 9, "0.00%": 10, "@": 49}

    def __init__(self):
        self.fonts = [(False, False, 11, "")]
        self.fills = ["none", "gray125"]
        self.borders = [False]
        self.custom_formats = {}
        self.xfs = [(0, 0, 0, 0, False)]
        self._index = {Style(): 0}

    def index(self, style):
        if style in self._index:
            return self._index[style]
        font = (style.bold, style.italic, style.size, style.color)
        if font not in self.fonts:
            self.fonts.append(font)
        fill = style.fill or "none"
        if fill not in self.fills:
            self.fills.append(fill)
        if style.border not in self.borders:
            self.borders.append(style.border)
        fmt = self._BUILTIN_FORMATS.get(style.number_format)
        if fmt is None:
            fmt = self.custom_formats.setdefault(style.number_format, 164 + len(self.custom_formats))
        xf = (fmt, self.fonts.index(font), self.fills.index(fill), self.borders.index(style.border), style.wrap)
        self.xfs.append(xf)
        self._index[style] = len(self.xfs) - 1
        return self._index[style]

    def xml(self):
        fmts = "".join(
            f'<numFmt numFmtId="{i}" formatCode="{escape(code, {chr(34): "&quot;"})}"/>'
            for code, i in self.custom_formats.items()
        )
        fonts = []
        for bold, italic, size, color in self.fonts:
            inner = ("<b/>" if bold else "") + ("<i/>" if italic else "") + f'<sz val="{size}"/>'
            inner += f'<color rgb="FF{color}"/>' if color else ""
            fonts.append(f'<font>{inner}<name val="Calibri"/><family val="2"/></font>')
        fills = []
        for fill in self.fills:
            if fill in ("none", "gray125"):
                fills.append(f'<fill><patternFill patternType="{fill}"/></fill>')
            else:
                fills.append(f'<fill><patternFill patternType="solid"><fgColor rgb="FF{fill}"/><bgColor indexed="64"/></patternFill></fill>')
        borders = []
        for on in self.borders:
            if on:
                side = '<{0} style="thin"><color rgb="FFBFBFBF"/></{0}>'
                borders.append("<border>" + "".join(side.format(s) for s in ("left", "right", "top", "bottom")) + "<diagonal/></border>")
            else:
                borders.append("<border><left/><right/><top/><bottom/><diagonal/></border>")
        xfs = []
        for fmt, font, fill, border, wrap in self.xfs:
            attrs = f'numFmtId="{fmt}" fontId="{font}" fillId="{fill}" borderId="{border}" xfId="0"'
            attrs += ' applyNumberFormat="1" applyFont="1" applyFill="1" applyBorder="1"'
            if wrap:
                xfs.append(f'<xf {attrs} applyAlignment="1"><alignment wrapText="1"/></xf>')
            else:
                xfs.append(f"<xf {attrs}/>")
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            + (f'<numFmts count="{len(self.custom_formats)}">{fmts}</numFmts>' if self.custom_formats else "")
            +
            f'<fonts count="{len(fonts)}">{"".join(fonts)}</fonts>'
            f'<fills count="{len(fills)}">{"".join(fills)}</fills>'
            f'<borders count="{len(borders)}">{"".join(borders)}</borders>'
            '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
            '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            "</styleSheet>"
        )
