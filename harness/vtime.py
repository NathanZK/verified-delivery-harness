"""Virtual-time parsing. The scenario clock (virtual_now), never the machine clock, drives date rules."""
from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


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


# The Halden Trail shift runs on US Eastern time (brief: "Monday 14 December 08:00 to Tuesday 15 December 20:00 US Eastern") and the
# world's `delivered_on` is "the local delivery date, day 0". virtual_now is an instant (UTC, offset or Z); day counts therefore use the
# LOCAL calendar date of that instant. [Assumed: the scenario's local zone is America/New_York; override with HALDEN_TZ.]
DEFAULT_TZ = "America/New_York"


def scenario_tz():
    name = os.environ.get("HALDEN_TZ", DEFAULT_TZ)
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError:
        if name == DEFAULT_TZ:
            return timezone(timedelta(hours=-5))      # shortcut: EST, correct for the Dec-Jan scenario; upgrade if tzdata is missing
        raise


def local_date(v) -> date:
    """The scenario-local calendar date of a virtual instant (a bare date is already a local date)."""
    s = str(v).strip()
    if isinstance(v, str) and len(s) == 10 and s[4] == "-" and s[7] == "-":
        return date.fromisoformat(s)
    return parse_virtual(v).astimezone(scenario_tz()).date()


def delivered_date(v) -> date:
    """`delivered_on` is already a local date; a full timestamp is converted to the local date."""
    s = str(v).strip()
    if len(s) == 10 and s[4] == "-" and s[7] == "-":
        return date.fromisoformat(s)
    return local_date(v)
