"""Virtual-time parsing. The scenario clock (virtual_now), never the machine clock, drives date rules."""
from __future__ import annotations

from datetime import date, datetime, timezone


def parse_virtual(v) -> datetime:
    """ISO 8601 (Z or offset or date only) or unix seconds -> aware UTC datetime. [Assumed formats]"""
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc)
    if isinstance(v, str):
        s = v.strip()
        try:
            return datetime.fromtimestamp(float(s), tz=timezone.utc)
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError as e:
            raise ValueError(f"unparseable virtual time: {v!r}") from e
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    raise ValueError(f"unparseable virtual time: {v!r}")


def to_date(dt: datetime) -> date:
    return dt.date()
