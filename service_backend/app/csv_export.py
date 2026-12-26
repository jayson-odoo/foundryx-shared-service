"""What the list exports share: one way to write the file, its days and its times."""
import csv
import io
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional, TypeVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.import_engine.sanitize import sanitize_row

T = TypeVar("T")


def first_zone(*names: Optional[str]) -> ZoneInfo:
    """The first usable zone name, else UTC. Never a refusal: it only decides how a time is written."""
    for name in names:
        if name:
            try:
                return ZoneInfo(name)
            except (ZoneInfoNotFoundError, ValueError, OSError):
                continue
    return ZoneInfo("UTC")


def dmy(value: datetime, zone: ZoneInfo) -> str:
    """"05/11/2026", as ``formatDmyDate`` writes it on screen."""
    return f"{value.astimezone(zone):%d/%m/%Y}"


def dmy_time(value: datetime, zone: ZoneInfo) -> str:
    """"05/11/2026, 3:04 pm", as ``formatDmyDateTime`` writes it on screen."""
    at = value.astimezone(zone)
    return f"{dmy(at, zone)}, {at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}"


def split_param(value: Optional[str]) -> List[str]:
    """A comma-separated query parameter as its items."""
    return [part.strip() for part in (value or "").split(",") if part.strip()]


def csv_text(
    labels: Dict[str, str],
    columns: List[str],
    rows: Iterable[T],
    cells: Callable[[T], Dict[str, object]],
) -> str:
    """``rows`` with the asked ``columns`` in that order, every column when none
    is asked, each cell safe to open in a spreadsheet."""
    columns = [c for c in columns if c in labels] or list(labels)
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(sanitize_row(labels[c] for c in columns))
    for row in rows:
        values = cells(row)
        writer.writerow(sanitize_row(values[c] for c in columns))
    return buffer.getvalue()
