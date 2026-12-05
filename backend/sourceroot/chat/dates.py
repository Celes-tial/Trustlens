"""Turn a date phrase into a real, validated time range. The model never builds a timestamp.

The classifier may only say *which* phrase it heard ("last week", "two months ago", "between two dates"). This module
computes the range from the clock and the person's time zone, and refuses anything that does not make sense. A range
that cannot be read is an error to ask about, never a quietly dropped filter: showing every investigation when the
person asked for last week would be a wrong answer that looks right.

Meanings (all in the person's own time zone, end exclusive):
  TODAY / YESTERDAY            that calendar day
  LAST_WEEK                    the past 7 days up to the end of today (a rolling week, not Monday to Sunday)
  THIS_WEEK                    Monday of this week up to the end of today
  PAST_N_DAYS(n)               the past n days up to the end of today
  DAYS_AGO(n)                  the one calendar day n days back
  THIS_MONTH / LAST_MONTH      this calendar month so far / the whole previous calendar month
  MONTHS_AGO(n)                the whole calendar month n months back ("two months ago" in November is September)
  THIS_YEAR / LAST_YEAR        calendar years
  absolute                     ISO dates (from and/or to), both inclusive
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from enum import Enum


class DateKind(str, Enum):
    NONE = "none"
    RELATIVE = "relative"
    ABSOLUTE = "absolute"


class RelativeRange(str, Enum):
    TODAY = "TODAY"
    YESTERDAY = "YESTERDAY"
    LAST_WEEK = "LAST_WEEK"
    THIS_WEEK = "THIS_WEEK"
    PAST_N_DAYS = "PAST_N_DAYS"
    DAYS_AGO = "DAYS_AGO"
    THIS_MONTH = "THIS_MONTH"
    LAST_MONTH = "LAST_MONTH"
    MONTHS_AGO = "MONTHS_AGO"
    THIS_YEAR = "THIS_YEAR"
    LAST_YEAR = "LAST_YEAR"


_NEEDS_N = {RelativeRange.PAST_N_DAYS: (1, 365), RelativeRange.DAYS_AGO: (1, 365), RelativeRange.MONTHS_AGO: (1, 36)}
EARLIEST = date(2020, 1, 1)


class DateError(ValueError):
    """The date phrase could not be turned into a sensible range."""


@dataclass(frozen=True)
class DateWindow:
    start: datetime | None        # inclusive, timezone-aware (UTC)
    end: datetime | None          # exclusive, timezone-aware (UTC)
    label: str


def person_tz(timezone_name: str | None, utc_offset_minutes: int | None) -> tzinfo:
    """The IANA zone if it is valid, else the browser's current UTC offset, else UTC."""
    if timezone_name:
        try:
            from zoneinfo import ZoneInfo

            return ZoneInfo(timezone_name)
        except Exception:  # noqa: BLE001 - unknown name or no tz database on this machine
            pass
    if utc_offset_minutes is not None and -840 <= utc_offset_minutes <= 840:
        return timezone(timedelta(minutes=utc_offset_minutes))
    return timezone.utc


def _midnight(day: date, tz: tzinfo) -> datetime:
    return datetime.combine(day, time.min, tzinfo=tz)


def _shift_month(day: date, months: int) -> date:
    index = day.year * 12 + (day.month - 1) + months
    return date(index // 12, index % 12 + 1, 1)


def _count(relative: RelativeRange, n: int | None) -> int:
    low, high = _NEEDS_N[relative]
    if n is None or isinstance(n, bool) or not isinstance(n, int) or not low <= n <= high:
        raise DateError(f"{relative.value} needs a whole number from {low} to {high}")
    return n


def _label(start: datetime | None, end: datetime | None, tz: tzinfo) -> str:
    def fmt(moment: datetime, with_year: bool) -> str:
        text = f"{moment:%b} {moment.day}"
        return f"{text}, {moment.year}" if with_year else text

    if start is None and end is None:
        return ""
    last = (end - timedelta(seconds=1)).astimezone(tz) if end is not None else None
    first = start.astimezone(tz) if start is not None else None
    if first is not None and last is not None:
        if first.date() == last.date():
            return fmt(first, True)
        return f"{fmt(first, first.year != last.year)} to {fmt(last, True)}"
    if first is not None:
        return f"from {fmt(first, True)}"
    return f"up to {fmt(last, True)}"  # type: ignore[arg-type]


def resolve_window(
    kind: DateKind,
    relative: RelativeRange | None = None,
    n: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    *,
    now: datetime,
    tz: tzinfo = timezone.utc,
) -> DateWindow | None:
    """The validated window, or None when no date was asked for. Raises ``DateError`` for a phrase that makes no sense."""
    if kind is DateKind.NONE:
        return None
    moment = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    today = moment.astimezone(tz).date()
    tomorrow = today + timedelta(days=1)
    start: datetime | None
    end: datetime | None

    if kind is DateKind.ABSOLUTE:
        try:
            first = date.fromisoformat(date_from) if date_from else None
            last = date.fromisoformat(date_to) if date_to else None
        except (TypeError, ValueError):
            raise DateError("dates must be written YYYY-MM-DD") from None
        if first is None and last is None:
            raise DateError("an absolute range needs at least one date")
        for day in (first, last):
            if day is not None and not EARLIEST <= day <= today + timedelta(days=366):
                raise DateError("date is outside the range TrustLens can search")
        if first is not None and last is not None and first > last:
            raise DateError("the start date is after the end date")
        start = _midnight(first, tz) if first else None
        end = _midnight(last + timedelta(days=1), tz) if last else None
    elif relative is None:
        raise DateError("a relative range needs a phrase")
    elif relative is RelativeRange.TODAY:
        start, end = _midnight(today, tz), _midnight(tomorrow, tz)
    elif relative is RelativeRange.YESTERDAY:
        start, end = _midnight(today - timedelta(days=1), tz), _midnight(today, tz)
    elif relative is RelativeRange.LAST_WEEK:
        start, end = _midnight(today - timedelta(days=7), tz), _midnight(tomorrow, tz)
    elif relative is RelativeRange.THIS_WEEK:
        start, end = _midnight(today - timedelta(days=today.weekday()), tz), _midnight(tomorrow, tz)
    elif relative is RelativeRange.PAST_N_DAYS:
        start, end = _midnight(today - timedelta(days=_count(relative, n)), tz), _midnight(tomorrow, tz)
    elif relative is RelativeRange.DAYS_AGO:
        day = today - timedelta(days=_count(relative, n))
        start, end = _midnight(day, tz), _midnight(day + timedelta(days=1), tz)
    elif relative is RelativeRange.THIS_MONTH:
        start, end = _midnight(today.replace(day=1), tz), _midnight(tomorrow, tz)
    elif relative is RelativeRange.LAST_MONTH:
        first_of_month = today.replace(day=1)
        start, end = _midnight(_shift_month(first_of_month, -1), tz), _midnight(first_of_month, tz)
    elif relative is RelativeRange.MONTHS_AGO:
        first_of_month = today.replace(day=1)
        month = _shift_month(first_of_month, -_count(relative, n))
        start, end = _midnight(month, tz), _midnight(_shift_month(month, 1), tz)
    elif relative is RelativeRange.THIS_YEAR:
        start, end = _midnight(date(today.year, 1, 1), tz), _midnight(tomorrow, tz)
    elif relative is RelativeRange.LAST_YEAR:
        start, end = _midnight(date(today.year - 1, 1, 1), tz), _midnight(date(today.year, 1, 1), tz)
    else:  # pragma: no cover - the enum is closed
        raise DateError("unknown date phrase")

    return DateWindow(
        start=start.astimezone(timezone.utc) if start else None,
        end=end.astimezone(timezone.utc) if end else None,
        label=_label(start, end, tz),
    )
