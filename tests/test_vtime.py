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
