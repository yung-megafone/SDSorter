"""
Activity calculations: coverage, usual hours and bursts.

Pure functions without database or GUI access. Times are seconds on one local
time scale; clock times are never averaged, because the average of 23:00 and
01:00 is not noon.
"""

from __future__ import annotations

from bisect import bisect_left
from collections import Counter
from datetime import date
from statistics import median
from typing import Iterable, NamedTuple, Optional

# Usual hours need this much data before they are shown.
MINIMUM_COVERED_DAYS = 5
MINIMUM_HEARD_DAYS = 3
# An hour counts as usual if heard on this many days, at this share of the peak.
MINIMUM_DAYS_PER_USUAL_HOUR = 2
USUAL_HOUR_SHARE_OF_PEAK = 0.5
# This much time without a recording on the talkgroup starts a new burst.
BURST_BREAK_MINUTES = 10
# Gaps with this much silence on every system say nothing about the talkgroup.
SCANNER_SILENCE_MINUTES = 60

SECONDS_PER_DAY = 86400


class HourCoverage(NamedTuple):
    """One clock hour in which any system was recorded."""

    day: str  # YYYY-MM-DD
    hour: int
    first_start: float
    last_end: float


class UsualHours(NamedTuple):
    days_heard: int
    days_covered: int
    has_enough_data: bool
    ranges: list[tuple[int, int]]  # (first hour, hour after the last), 0-23


class BurstSummary(NamedTuple):
    bursts: int
    typical_per_active_day: float
    typical_gap_seconds: Optional[float]  # None without a usable gap


def convert_to_seconds(started_at: str, day_cache: dict[str, int]) -> int:
    """Convert 'YYYY-MM-DD HH:MM:SS'. day_cache avoids parsing each date again."""
    day = started_at[:10]
    if day not in day_cache:
        day_cache[day] = date.fromisoformat(day).toordinal() * SECONDS_PER_DAY
    return (
        day_cache[day]
        + int(started_at[11:13]) * 3600
        + int(started_at[14:16]) * 60
        + int(started_at[17:19])
    )


def join_neighboring_hours(hours: Iterable[int]) -> list[tuple[int, int]]:
    """Join hours into (start, end) ranges, including across midnight."""
    selected = set(hours)
    if len(selected) == 24:
        return [(0, 0)]
    ranges = []
    for start in sorted(selected):
        if (start - 1) % 24 in selected:
            continue
        end = start
        while end % 24 in selected:
            end += 1
        ranges.append((start, end % 24))
    return ranges


def calculate_usual_hours(
    heard_hours: Iterable[tuple[str, int]],
    covered_hours: Iterable[tuple[str, int]],
) -> UsualHours:
    """
    Find the hours in which something is usually heard.

    Both arguments hold (day, hour) pairs. The rate of an hour is the number of
    days heard in it divided by the number of days covered in it.
    """
    heard, covered = set(heard_hours), set(covered_hours)
    days_heard = len({day for day, _ in heard})
    days_covered = len({day for day, _ in covered})
    if days_covered < MINIMUM_COVERED_DAYS or days_heard < MINIMUM_HEARD_DAYS:
        return UsualHours(days_heard, days_covered, False, [])

    heard_days_per_hour = Counter(hour for _, hour in heard)
    covered_days_per_hour = Counter(hour for _, hour in covered)
    # One lucky day in a barely covered hour must not set the peak, so hours
    # with too few days are left out before looking for it.
    rates = {
        hour: days / max(days, covered_days_per_hour[hour])
        for hour, days in heard_days_per_hour.items()
        if days >= MINIMUM_DAYS_PER_USUAL_HOUR
    }
    peak_rate = max(rates.values(), default=0)
    usual = [
        hour for hour, rate in rates.items() if rate >= peak_rate * USUAL_HOUR_SHARE_OF_PEAK
    ]
    return UsualHours(days_heard, days_covered, True, join_neighboring_hours(usual))


def describe_usual_hours(usual_hours: UsualHours) -> str:
    heard_text = (
        f"Heard on {usual_hours.days_heard:,} of {usual_hours.days_covered:,} covered days"
    )
    if not usual_hours.has_enough_data:
        return f"{heard_text}. Usual hours: Not enough data yet"
    if not usual_hours.ranges:
        return f"{heard_text}, at no regular hours"
    if usual_hours.ranges == [(0, 0)]:
        return f"{heard_text}, at all hours"
    texts = [f"{start:02d}:00-{end:02d}:00" for start, end in usual_hours.ranges]
    if len(texts) > 1:
        texts[-2:] = [f"{texts[-2]} and {texts[-1]}"]
    return f"{heard_text}, mostly {', '.join(texts)}"


def find_scanner_silences(coverage: Iterable[HourCoverage]) -> list[tuple[float, float]]:
    """
    Find long periods without a recording from any system, in time order.

    A silence this long always crosses into another clock hour, so the first
    and last recording of each hour are enough.
    """
    silences = []
    latest_end: Optional[float] = None
    for hour in sorted(coverage, key=lambda hour: hour.first_start):
        if (
            latest_end is not None
            and hour.first_start - latest_end >= SCANNER_SILENCE_MINUTES * 60
        ):
            silences.append((latest_end, hour.first_start))
        latest_end = max(hour.last_end, latest_end or hour.last_end)
    return silences


def group_into_bursts(
    recordings: Iterable[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Group (start, end) recordings, sorted by start, into (start, end) bursts."""
    bursts: list[tuple[float, float]] = []
    for start, end in recordings:
        if bursts and start - bursts[-1][1] < BURST_BREAK_MINUTES * 60:
            bursts[-1] = (bursts[-1][0], max(end, bursts[-1][1]))
        else:
            bursts.append((start, end))
    return bursts


def summarize_bursts(
    recordings: Iterable[tuple[float, float]],
    scanner_silences: list[tuple[float, float]],
) -> Optional[BurstSummary]:
    """Summarize one talkgroup's bursts, or return None without recordings."""
    bursts = group_into_bursts(recordings)
    if not bursts:
        return None
    bursts_per_day = Counter(int(start // SECONDS_PER_DAY) for start, _ in bursts)

    silence_starts = [start for start, _ in scanner_silences]
    gaps = []
    for (_, previous_end), (next_start, _) in zip(bursts, bursts[1:]):
        # A silence that touches the gap lies inside it: the talkgroup's own
        # recordings on both sides would have ended the silence.
        index = bisect_left(silence_starts, next_start) - 1
        if index >= 0 and scanner_silences[index][1] > previous_end:
            continue
        gaps.append(next_start - previous_end)

    return BurstSummary(
        len(bursts), median(bursts_per_day.values()), median(gaps) if gaps else None
    )


def format_gap(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes:02d} min"
    return f"{hours / 24:.1f} days"


def describe_bursts(summary: BurstSummary) -> str:
    per_day = f"{summary.typical_per_active_day:g}"
    noun = "burst" if per_day == "1" else "bursts"
    text = f"Typically {per_day} {noun} per active day"
    if summary.typical_gap_seconds is None:
        return text
    return f"{text}, {format_gap(summary.typical_gap_seconds)} apart"
