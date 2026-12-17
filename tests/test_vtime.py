from datetime import date, datetime, timezone

from harness.vtime import parse_virtual, to_date


def test_iso_with_z_and_offset_and_epoch():
    a = parse_virtual("2025-12-14T10:00:00Z")
    b = parse_virtual("2025-12-14T13:00:00+03:00")
    c = parse_virtual(1765706400)
    assert a == b == c == datetime(2025, 12, 14, 10, 0, tzinfo=timezone.utc)


def test_date_only_and_to_date():
    assert to_date(parse_virtual("2025-12-14")) == date(2025, 12, 14)


def test_unparseable_raises_value_error():
    import pytest
    with pytest.raises(ValueError):
        parse_virtual("someday")


def test_local_date_follows_the_scenario_zone(monkeypatch):
    from datetime import date
    from harness.vtime import local_date
    night = "2025-12-15T03:00:00Z"                                    # 22:00 the evening before in New York
    assert local_date(night) == date(2025, 12, 15)                    # default zone: UTC
    monkeypatch.setenv("SCENARIO_TZ", "America/New_York")
    assert local_date(night) == date(2025, 12, 14)
    assert local_date("2025-12-14") == date(2025, 12, 14)             # a bare date is already local
