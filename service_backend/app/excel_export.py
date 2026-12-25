"""The shared Excel style of an exported list: bold heading row that stays in view, a filter on it,
columns as wide as their text. Every cell is TEXT: a value a person typed never becomes a formula."""
import io
from typing import List, Sequence

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Font
from openpyxl.utils import get_column_letter

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_WIDTH = 60


def build_xlsx(title: str, headings: Sequence[str], rows: Sequence[Sequence[str]]) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = title[:31]
    widths: List[int] = [len(h) for h in headings]
    for r, values in enumerate([headings, *rows], start=1):
        for c, value in enumerate(values, start=1):
            text = ILLEGAL_CHARACTERS_RE.sub("", str(value))
            cell = sheet.cell(row=r, column=c, value=text)
            cell.data_type = "s"  # openpyxl reads "=..." as a formula
            widths[c - 1] = max(widths[c - 1], len(text))
            if r == 1:
                cell.font = Font(bold=True)
    for c, width in enumerate(widths, start=1):
        sheet.column_dimensions[get_column_letter(c)].width = min(width, MAX_WIDTH) + 2
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()
