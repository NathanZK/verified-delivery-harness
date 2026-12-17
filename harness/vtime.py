"""Virtual-time parsing. The scenario clock (virtual_now), never the machine clock, drives date rules."""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo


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


# A scenario's dates are LOCAL dates of its own zone, while virtual_now is an instant (UTC, offset or Z). Date rules should use local_date().
# The zone is client knowledge: set SCENARIO_TZ (an IANA name, e.g. America/New_York). Default UTC.
DEFAULT_TZ = "UTC"


def scenario_tz():
    return ZoneInfo(os.environ.get("SCENARIO_TZ", DEFAULT_TZ))


def local_date(v) -> date:
    """The scenario-local calendar date of a virtual instant (a bare date is already a local date)."""
    s = str(v).strip()
    if isinstance(v, str) and len(s) == 10 and s[4] == "-" and s[7] == "-":
        return date.fromisoformat(s)
    return parse_virtual(v).astimezone(scenario_tz()).date()
