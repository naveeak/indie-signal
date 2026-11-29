from __future__ import annotations

from datetime import UTC, datetime

from project_signal.dates import format_ist, month_bounds_utc, parse_datetime


def test_parse_iso_and_gdelt() -> None:
    assert parse_datetime("2024-11-28T12:00:00Z") == datetime(2024, 11, 28, 12, tzinfo=UTC)
    assert parse_datetime("20241128T120000Z") == datetime(2024, 11, 28, 12, tzinfo=UTC)


def test_parse_rss_struct_time() -> None:
    import time

    struct = time.strptime("Wed, 02 Oct 2024 13:00:00 GMT", "%a, %d %b %Y %H:%M:%S %Z")
    parsed = parse_datetime(struct)
    assert parsed is not None
    assert parsed.year == 2024


def test_parse_invalid_returns_none() -> None:
    assert parse_datetime("not a date") is None
    assert parse_datetime(None) is None


def test_month_bounds_and_display() -> None:
    start, end = month_bounds_utc(datetime(2024, 12, 15, tzinfo=UTC))
    assert start == datetime(2024, 12, 1, tzinfo=UTC)
    assert end == datetime(2025, 1, 1, tzinfo=UTC)
    assert "IST" in format_ist(datetime(2024, 1, 1, tzinfo=UTC))
