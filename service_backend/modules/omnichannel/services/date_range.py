"""The Date range step (ecohub-nextjs #1489): Inside between two local date and
times, both minutes included, else Outside. The time zone is the one Business
hours uses (the workspace's row, else the tenant default)."""
from datetime import datetime
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app import clock

from .business_hours import BusinessHoursService
from .workflow_actions import ActionError, _require_module_active, _step_workspace

_FORMAT = "%Y-%m-%dT%H:%M"


def _parse(value: Any) -> Optional[datetime]:
    try:
        return datetime.strptime(str(value or ""), _FORMAT)
    except ValueError:
        return None


def date_range_issues(label: str, config: Dict[str, Any]) -> List[str]:
    """What stops the step from being published. An empty field is already
    named by the required-field check."""
    values = {name: (config or {}).get(key) for name, key in (("start", "startAt"), ("end", "endAt"))}
    issues = [
        f'"{label}": the {name} is not a date and time.'
        for name, value in values.items()
        if value and _parse(value) is None
    ]
    start, end = _parse(values["start"]), _parse(values["end"])
    if start and end and end < start:
        issues.append(f'"{label}": the end is before the start.')
    return issues


def omnichannel_date_range(
    db: Session, tenant_id: str, config: Dict[str, Any], ctx: Dict[str, Any]
) -> Dict[str, Any]:
    _require_module_active(db, tenant_id)
    workspace_id = _step_workspace(db, tenant_id, config, ctx)
    start, end = _parse(config.get("startAt")), _parse(config.get("endAt"))
    if start is None or end is None or end < start:
        raise ActionError("The date range is not configured.")
    resolved = BusinessHoursService(db).resolve(tenant_id, workspace_id)
    if resolved is None:
        raise ActionError("Set the time zone in Business hours for this workspace.")
    tzname = resolved[0]
    checked_at = clock.now()
    local = checked_at.astimezone(ZoneInfo(tzname)).replace(second=0, microsecond=0, tzinfo=None)
    inside = start <= local <= end
    return {
        "isInside": inside,
        "checkedAt": checked_at.isoformat().replace("+00:00", "Z"),
        "timezone": tzname,
        "branch": "inside" if inside else "outside",
    }
