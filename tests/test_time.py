"""Tests for zettel.time — UTC SQLite vs vault timezone."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest
from zettel.time import (
    format_local_datetime,
    now_filename_ts,
    now_utc_iso,
    now_vault_iso,
    vault_date_iso,
)


def test_now_utc_iso_has_offset():
    raw = now_utc_iso()
    dt = datetime.fromisoformat(raw)
    assert dt.tzinfo is not None
    assert dt.utcoffset().total_seconds() == 0


def test_now_vault_iso_america_sao_paulo_offset():
    raw = now_vault_iso("America/Sao_Paulo")
    dt = datetime.fromisoformat(raw)
    assert dt.tzinfo is not None
    # Standard time UTC-3 (DST may be -2; both are valid offsets)
    offset_hours = dt.utcoffset().total_seconds() / 3600
    assert offset_hours in (-3, -2)


def test_format_local_datetime_from_utc():
    utc = datetime(2026, 3, 15, 15, 30, tzinfo=UTC).isoformat()
    shown = format_local_datetime(utc, "America/Sao_Paulo", style="datetime")
    assert shown == "15/03/2026 12:30"


def test_format_local_datetime_accepts_the_datetime_yaml_reads():
    """Frontmatter timestamps come back as datetime, not text (#book detail)."""
    import yaml

    loaded = yaml.safe_load("created_at: 2026-03-15T15:30:00+00:00")
    assert isinstance(loaded["created_at"], datetime)
    shown = format_local_datetime(loaded["created_at"], "America/Sao_Paulo", style="date")
    assert shown == "15/03/2026"


def test_format_local_datetime_accepts_a_yaml_date():
    import yaml

    loaded = yaml.safe_load("updated_at: 2026-03-15")
    value = loaded["updated_at"]
    assert format_local_datetime(value, "America/Sao_Paulo", style="date") == "15/03/2026"
    assert format_local_datetime(value, "America/Sao_Paulo", style="datetime") == "15/03/2026 00:00"


def test_format_local_datetime_date_style():
    utc = datetime(2026, 3, 15, 15, 30, tzinfo=UTC).isoformat()
    assert format_local_datetime(utc, "America/Sao_Paulo", style="date") == "15/03/2026"


def test_local_dt_filter_renders_blank_when_the_timestamp_is_missing():
    from zettel.web.rendering import _local_dt_filter

    assert _local_dt_filter(None) == ""
    assert _local_dt_filter("") == ""


def test_format_local_datetime_rejects_naive():
    with pytest.raises(ValueError, match="timezone-aware"):
        format_local_datetime("2026-03-15T12:00:00", "America/Sao_Paulo")


def test_now_filename_ts_uses_vault_zone():
    fixed = datetime(2026, 6, 10, 14, 5, 9, tzinfo=ZoneInfo("America/Sao_Paulo"))

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed if tz else datetime.now(UTC)

    import zettel.time as time_mod

    original = time_mod.datetime
    time_mod.datetime = _FixedDatetime  # type: ignore[misc, assignment]
    try:
        assert now_filename_ts("America/Sao_Paulo") == "20260610-140509"
    finally:
        time_mod.datetime = original


def test_vault_date_iso():
    fixed = datetime(2026, 1, 2, 23, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed if tz else datetime.now(UTC)

    import zettel.time as time_mod

    original = time_mod.datetime
    time_mod.datetime = _FixedDatetime  # type: ignore[misc, assignment]
    try:
        assert vault_date_iso("America/Sao_Paulo") == "2026-01-02"
    finally:
        time_mod.datetime = original
