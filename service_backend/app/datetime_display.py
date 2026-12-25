"""Dates in words for files and messages the server writes, as the screens show them."""
from datetime import datetime
from zoneinfo import ZoneInfo


def dmy_date_time(value: datetime, zone: ZoneInfo) -> str:
    """"05/11/2026, 3:04 pm", as ``formatDmyDateTime`` writes it on screen."""
    at = value.astimezone(zone)
    return f"{at:%d/%m/%Y}, {at.hour % 12 or 12}:{at:%M} {'am' if at.hour < 12 else 'pm'}"
