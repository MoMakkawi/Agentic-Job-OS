"""Pure-Python 5-field cron expression validator and UTC next-run calculator."""

from __future__ import annotations

import calendar
from datetime import datetime, timedelta, timezone
from typing import Optional


def _parse_cron_field(token: str, min_val: int, max_val: int, *, is_dow: bool = False) -> set[int]:
    field = (token or "").strip()
    if not field:
        raise ValueError("Empty cron field.")

    values: set[int] = set()
    for part in field.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"Invalid empty list element in cron field '{field}'.")

        step = 1
        base = part
        if "/" in part:
            pieces = part.split("/")
            if len(pieces) != 2 or not pieces[1].isdigit():
                raise ValueError(f"Invalid step syntax '{part}' in cron field '{field}'.")
            base = pieces[0].strip()
            step = int(pieces[1])
            if step <= 0:
                raise ValueError(f"Cron step must be positive in '{part}'.")

        if base == "*":
            start, end = min_val, max_val
        elif "-" in base:
            bounds = base.split("-")
            if len(bounds) != 2 or not bounds[0].isdigit() or not bounds[1].isdigit():
                raise ValueError(f"Invalid range syntax '{part}' in cron field '{field}'.")
            start, end = int(bounds[0]), int(bounds[1])
            if start > end:
                raise ValueError(f"Range start > end in cron field '{part}'.")
        elif base.isdigit():
            val = int(base)
            start = val
            end = max_val if "/" in part else val
        else:
            raise ValueError(f"Invalid cron token '{part}' in field '{field}'.")

        upper_limit = 7 if is_dow else max_val
        if start < min_val or end > upper_limit:
            raise ValueError(
                f"Cron value out of range [{min_val}, {upper_limit}] in '{part}'."
            )

        for v in range(start, end + 1, step):
            values.add(0 if (is_dow and v == 7) else v)

    if not values:
        raise ValueError(f"Cron field '{field}' produced no valid values.")
    return values


def parse_cron_expression(expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int], bool, bool]:
    """Parse a 5-field cron expression (minute hour day month day_of_week)."""
    parts = (expr or "").strip().split()
    if len(parts) != 5:
        raise ValueError(
            f"Cron expression must have exactly 5 fields (min hour dom mon dow); got {len(parts)}."
        )
    minutes = _parse_cron_field(parts[0], 0, 59)
    hours = _parse_cron_field(parts[1], 0, 23)
    days = _parse_cron_field(parts[2], 1, 31)
    months = _parse_cron_field(parts[3], 1, 12)
    dows = _parse_cron_field(parts[4], 0, 6, is_dow=True)
    dom_wildcard = parts[2].strip() == "*"
    dow_wildcard = parts[4].strip() == "*"
    return minutes, hours, days, months, dows, dom_wildcard, dow_wildcard


def validate_cron_expression(expr: str) -> None:
    """Validate a 5-field cron expression and confirm a reachable run exists."""
    parse_cron_expression(expr)
    # Also ensure impossible combinations like Feb 31 fail fast
    compute_next_cron_run(expr, datetime.now(timezone.utc))


def _cron_dow(dt: datetime) -> int:
    # Python weekday: Mon=0..Sun=6 -> Cron DOW: Sun=0, Mon=1..Sat=6
    return (dt.weekday() + 1) % 7


def _day_matches(
    dt: datetime,
    days: set[int],
    dows: set[int],
    dom_wildcard: bool,
    dow_wildcard: bool,
) -> bool:
    dom_ok = dt.day in days
    dow_ok = _cron_dow(dt) in dows
    if dom_wildcard and dow_wildcard:
        return True
    if dom_wildcard:
        return dow_ok
    if dow_wildcard:
        return dom_ok
    # Standard cron semantics: when both restricted, match either DOM or DOW
    return dom_ok or dow_ok


def compute_next_cron_run(expr: str, after: datetime) -> datetime:
    """Compute the next UTC datetime strictly after `after` matching `expr`."""
    minutes, hours, days, months, dows, dom_wild, dow_wild = parse_cron_expression(expr)
    if after.tzinfo is None:
        after = after.replace(tzinfo=timezone.utc)
    else:
        after = after.astimezone(timezone.utc)

    # Start at the next full minute
    candidate = (after.replace(second=0, microsecond=0) + timedelta(minutes=1))
    end_year = after.year + 4

    min_sorted = sorted(minutes)
    hour_sorted = sorted(hours)

    while candidate.year <= end_year:
        if candidate.month not in months:
            if candidate.month == 12:
                candidate = datetime(candidate.year + 1, 1, 1, 0, 0, tzinfo=timezone.utc)
            else:
                candidate = datetime(candidate.year, candidate.month + 1, 1, 0, 0, tzinfo=timezone.utc)
            continue

        if not _day_matches(candidate, days, dows, dom_wild, dow_wild):
            days_in_month = calendar.monthrange(candidate.year, candidate.month)[1]
            if candidate.day >= days_in_month:
                if candidate.month == 12:
                    candidate = datetime(candidate.year + 1, 1, 1, 0, 0, tzinfo=timezone.utc)
                else:
                    candidate = datetime(candidate.year, candidate.month + 1, 1, 0, 0, tzinfo=timezone.utc)
            else:
                candidate = datetime(candidate.year, candidate.month, candidate.day + 1, 0, 0, tzinfo=timezone.utc)
            continue

        if candidate.hour not in hours:
            next_hours = [h for h in hour_sorted if h > candidate.hour]
            if next_hours:
                candidate = candidate.replace(hour=next_hours[0], minute=min_sorted[0])
            else:
                candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
            continue

        if candidate.minute not in minutes:
            next_mins = [m for m in min_sorted if m > candidate.minute]
            if next_mins:
                candidate = candidate.replace(minute=next_mins[0])
            else:
                candidate = (candidate + timedelta(hours=1)).replace(minute=0)
            continue

        return candidate

    raise ValueError(f"Cron expression '{expr}' has no valid run time within 4 years.")


def compute_next_run(
    schedule_type: str,
    *,
    interval_seconds: Optional[int] = None,
    cron_expression: Optional[str] = None,
    after: Optional[datetime] = None,
) -> str:
    """Return the next UTC ISO-8601 execution timestamp for an interval or cron schedule."""
    base = after.astimezone(timezone.utc) if (after and after.tzinfo) else (
        after.replace(tzinfo=timezone.utc) if after else datetime.now(timezone.utc)
    )
    stype = (schedule_type or "").strip().lower()
    if stype == "interval":
        if interval_seconds is None or int(interval_seconds) < 60:
            raise ValueError("interval_seconds must be at least 60.")
        nxt = base + timedelta(seconds=int(interval_seconds))
        return nxt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    if stype == "cron":
        if not cron_expression:
            raise ValueError("cron_expression is required for cron schedules.")
        nxt = compute_next_cron_run(cron_expression, base)
        return nxt.replace(microsecond=0).isoformat().replace("+00:00", "Z")
    raise ValueError(f"Unsupported schedule_type '{schedule_type}'. Use 'interval' or 'cron'.")
