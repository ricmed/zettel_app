"""Timestamps: UTC for SQLite, vault_timezone for Obsidian frontmatter."""

from __future__ import annotations

from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo


def now_utc_iso() -> str:
    """ISO 8601 UTC for SQLite and operational rows."""
    return datetime.now(UTC).isoformat(timespec="seconds")


def now_vault_iso(vault_timezone: str) -> str:
    """ISO 8601 with explicit offset for vault frontmatter."""
    return datetime.now(ZoneInfo(vault_timezone)).isoformat(timespec="seconds")


def now_filename_ts(vault_timezone: str) -> str:
    """Compact local timestamp for note filenames (ASK/ART)."""
    return datetime.now(ZoneInfo(vault_timezone)).strftime("%Y%m%d-%H%M%S")


def vault_date_iso(vault_timezone: str) -> str:
    """Calendar date in vault_timezone (skill export headers)."""
    return datetime.now(ZoneInfo(vault_timezone)).date().isoformat()


def format_local_datetime(
    iso_text: str | datetime | date,
    vault_timezone: str,
    *,
    style: str = "datetime",
) -> str:
    """Render a timestamp in vault_timezone for the UI.

    SQLite stores text. ``yaml.safe_load`` of the same frontmatter returns a
    ``datetime`` (offset present) or a ``date`` (``2026-12-10``). A calendar
    date is midnight in the vault zone: it is not shifted from another offset,
    and ``style`` still chooses the date or the date and time.
    """
    if isinstance(iso_text, datetime):
        dt = iso_text
    elif isinstance(iso_text, date):
        dt = datetime(
            iso_text.year,
            iso_text.month,
            iso_text.day,
            tzinfo=ZoneInfo(vault_timezone),
        )
    else:
        dt = datetime.fromisoformat(iso_text)
    if dt.tzinfo is None:
        msg = f"timestamp must be timezone-aware: {iso_text!r}"
        raise ValueError(msg)
    local = dt.astimezone(ZoneInfo(vault_timezone))
    if style == "date":
        return local.strftime("%d/%m/%Y")
    return local.strftime("%d/%m/%Y %H:%M")
