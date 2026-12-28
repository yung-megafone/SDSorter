"""Explorer queries on the recording index. This module has no GUI imports."""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Iterator, NamedTuple, Optional

from sdsorter_activity import (
    SECONDS_PER_DAY,
    BurstSummary,
    HourCoverage,
    UsualHours,
    calculate_usual_hours,
    convert_to_seconds,
    find_scanner_silences,
    summarize_bursts,
)
from sdsorter_index import choose_display_name, format_frequency

RECORDINGS_PER_PAGE = 200
RECORDINGS_PER_NAME = 50


@dataclass(frozen=True)
class Filters:
    """Empty values mean no restriction. Days are YYYY-MM-DD and inclusive."""

    system: str = ""
    department: str = ""
    first_day: str = ""
    last_day: str = ""
    search: str = ""


class Subject(NamedTuple):
    """
    A talkgroup or a radio, always within one system.

    For talkgroups, identifier is the TGID; conventional channels have no TGID
    and use frequency_hz. For radios, identifier is a UID, or a name if
    is_alias is set.
    """

    kind: str  # "talkgroup" or "radio"
    system: str
    identifier: str
    frequency_hz: Optional[int] = None
    is_alias: bool = False

    @property
    def label(self) -> str:
        return self.identifier or format_frequency(self.frequency_hz) or "Unidentified"


class TalkgroupRow(NamedTuple):
    subject: Subject
    name: str
    recordings: int
    airtime: float
    radios: int
    days_heard: int
    last_heard: str


class RadioRow(NamedTuple):
    subject: Subject
    name: str
    recordings: int
    airtime: float
    talkgroups: int
    days_heard: int
    last_heard: str


class RelatedRow(NamedTuple):
    """A radio heard on a talkgroup, or a talkgroup a radio was heard on."""

    subject: Subject
    name: str
    recordings: int
    share: float
    first_heard: str
    last_heard: str


class RecordingRow(NamedTuple):
    recording_id: int
    started_at: str
    duration: Optional[float]
    talkgroup: str
    channel: str
    radios: str
    path: str
    is_missing: bool


@dataclass
class SubjectDetails:
    subject: Subject
    name: str = ""
    recordings: int = 0
    airtime: float = 0.0
    first_heard: str = ""
    last_heard: str = ""
    usual_hours: Optional[UsualHours] = None
    bursts: Optional[BurstSummary] = None  # Talkgroups only
    recordings_per_day: Counter = field(default_factory=Counter)  # "YYYY-MM-DD"
    recordings_per_weekday_hour: Counter = field(default_factory=Counter)  # (0-6, 0-23)
    related: list[RelatedRow] = field(default_factory=list)


# Conventional channels are identified by frequency; on trunked talkgroups the
# frequency changes from one recording to the next.
CHANNEL_FREQUENCY_SQL = "CASE WHEN r.tgid = '' THEN r.frequency_hz END"
DAY_SQL = "substr(r.started_at, 1, 10)"  # Unlike r.day, covered by the indexes.


def build_day_conditions(filters: Filters) -> tuple[list[str], list]:
    conditions: list[str] = []
    values: list = []
    if filters.first_day:
        conditions.append("r.started_at >= ?")
        values.append(filters.first_day)
    if filters.last_day:
        conditions.append("r.started_at < ?")
        values.append(
            (date.fromisoformat(filters.last_day) + timedelta(days=1)).isoformat()
        )
    return conditions, values


def build_filter_conditions(filters: Filters) -> tuple[list[str], list]:
    """Return conditions on recordings r. The search box only narrows the lists."""
    conditions, values = build_day_conditions(filters)
    if filters.system:
        conditions.append("r.system = ?")
        values.append(filters.system)
    if filters.department:
        conditions.append("r.department = ?")
        values.append(filters.department)
    return conditions, values


def build_where(conditions: list[str]) -> str:
    return " WHERE " + " AND ".join(conditions) if conditions else ""


def build_subject_source(subject: Subject, filters: Filters) -> tuple[str, list]:
    """Return 'FROM ... WHERE ...' selecting one subject's recordings as r."""
    conditions, values = build_filter_conditions(replace(filters, system=""))
    if subject.kind == "radio":
        source = (
            " FROM recording_radios own CROSS JOIN recordings r ON r.id = own.recording_id"
        )
        own_conditions = ["own.radio = ?", "own.is_alias = ?", "r.system = ?"]
        own_values = [subject.identifier, int(subject.is_alias), subject.system]
    else:
        source = " FROM recordings r"
        own_conditions = ["r.system = ?", "r.tgid = ?"]
        own_values = [subject.system, subject.identifier]
        if not subject.identifier:
            own_conditions.append("r.frequency_hz IS ?")
            own_values.append(subject.frequency_hz)
    return source + build_where(own_conditions + conditions), own_values + values


def load_filter_choices(connection: sqlite3.Connection) -> dict[str, list[str]]:
    """Return each system's departments."""
    choices: dict[str, list[str]] = {}
    for system, department in connection.execute(
        "SELECT DISTINCT system, department FROM recordings ORDER BY 1, 2"
    ):
        choices.setdefault(system, [])
        if department:
            choices[system].append(department)
    return choices


class ListCache:
    """
    Loads the talkgroup and radio lists, remembering recent results.

    The search box is applied to a remembered list, so typing stays quick.
    """

    MAXIMUM_ENTRIES = 12

    def __init__(self) -> None:
        self._data_version = None
        self._entries: dict = {}

    def _remember(self, connection, key, load):
        data_version = connection.execute("PRAGMA data_version").fetchone()[0]
        if data_version != self._data_version:
            self._entries.clear()
            self._data_version = data_version
        if key not in self._entries:
            if len(self._entries) >= self.MAXIMUM_ENTRIES:
                self._entries.pop(next(iter(self._entries)))
            self._entries[key] = load()
        return self._entries[key]

    def load(self, connection: sqlite3.Connection, kind: str, filters: Filters) -> list:
        """Return the rows of one list, matching every filter."""
        base_filters = replace(filters, search="")
        load_rows = _load_talkgroup_rows if kind == "talkgroup" else _load_radio_rows
        rows = self._remember(
            connection, (kind, base_filters), lambda: load_rows(connection, base_filters)
        )
        search_text = filters.search.strip().lower()
        if not search_text:
            return rows

        # A full TGID finds the radios on it; a full UID finds its talkgroups.
        conditions, values = build_filter_conditions(base_filters)
        if kind == "talkgroup":
            conditions.append("own.radio = ?")
            selected = f"DISTINCT r.system, r.tgid, {CHANNEL_FREQUENCY_SQL}, 0"
            source = "recording_radios own CROSS JOIN recordings r ON r.id = own.recording_id"
        else:
            conditions.append("r.tgid = ?")
            selected = "DISTINCT r.system, own.radio, NULL, own.is_alias"
            source = "recordings r CROSS JOIN recording_radios own ON own.recording_id = r.id"
            if not base_filters.system:
                # Naming the systems lets the (system, tgid) index be used.
                conditions.append("r.system IN (SELECT DISTINCT system FROM recordings)")
        linked = {
            Subject(kind, system, identifier, frequency_hz, bool(is_alias))
            for system, identifier, frequency_hz, is_alias in connection.execute(
                f"SELECT {selected} FROM {source}{build_where(conditions)}",
                values + [filters.search.strip()],
            )
        }
        return [
            row
            for row in rows
            if search_text in row.name.lower()
            or search_text in row.subject.label.lower()
            or row.subject in linked
        ]


def find_talkgroup_name(
    connection: sqlite3.Connection, talkgroup: Subject, filters: Filters
) -> str:
    """
    Return the most common channel name on the talkgroup's latest recordings.

    One recording is not enough: the scanner sometimes stores the name of the
    channel it was on before. Older names are ignored so a rename shows up.
    """
    source, values = build_subject_source(talkgroup, filters)
    names = Counter(
        name
        for (name,) in connection.execute(
            f"SELECT r.channel{source} AND r.channel != ''"
            " ORDER BY r.started_at DESC LIMIT ?",
            values + [RECORDINGS_PER_NAME],
        )
    )
    return choose_display_name(names)


def _load_talkgroup_rows(
    connection: sqlite3.Connection, filters: Filters
) -> list[TalkgroupRow]:
    conditions, values = build_filter_conditions(filters)
    rows = []
    # Trunked talkgroups are kept apart so the (system, tgid) index can group them.
    for tgid_condition, frequency_sql, grouping in (
        ("r.tgid != ''", "NULL", "r.system, r.tgid"),
        ("r.tgid = ''", "r.frequency_hz", "r.system, r.tgid, r.frequency_hz"),
    ):
        where = build_where(conditions + [tgid_condition])
        columns = f"SELECT r.system, r.tgid, {frequency_sql}"
        radio_counts = {
            (system, tgid, frequency_hz): numbered + named
            for system, tgid, frequency_hz, numbered, named in connection.execute(
                f"{columns},"
                " COUNT(DISTINCT CASE WHEN NOT own.is_alias THEN own.radio END),"
                " COUNT(DISTINCT CASE WHEN own.is_alias THEN own.radio END)"
                " FROM recordings r CROSS JOIN recording_radios own"
                f" ON own.recording_id = r.id{where} GROUP BY {grouping}",
                values,
            )
        }
        for system, tgid, frequency_hz, count, airtime, days, last in connection.execute(
            f"{columns}, COUNT(*), IFNULL(SUM(r.duration), 0),"
            f" COUNT(DISTINCT {DAY_SQL}), MAX(r.started_at)"
            f" FROM recordings r{where} GROUP BY {grouping}",
            values,
        ).fetchall():
            subject = Subject("talkgroup", system, tgid, frequency_hz)
            rows.append(
                TalkgroupRow(
                    subject,
                    find_talkgroup_name(connection, subject, filters),
                    count,
                    airtime,
                    radio_counts.get((system, tgid, frequency_hz), 0),
                    days,
                    last,
                )
            )
    return rows


def _load_radio_rows(connection: sqlite3.Connection, filters: Filters) -> list[RadioRow]:
    conditions, values = build_filter_conditions(filters)
    return [
        RadioRow(
            Subject("radio", system, radio, None, bool(is_alias)),
            name,
            count,
            airtime,
            talkgroups,
            days,
            last,
        )
        for (system, radio, is_alias, name, count, airtime, talkgroups, days,
             last) in connection.execute(
            "SELECT r.system, own.radio, own.is_alias, MAX(own.name), COUNT(*),"
            " IFNULL(SUM(r.duration), 0),"
            " COUNT(DISTINCT CASE WHEN r.tgid = '' THEN 'f' || r.frequency_hz"
            " ELSE r.tgid END),"
            f" COUNT(DISTINCT {DAY_SQL}), MAX(r.started_at)"
            " FROM recording_radios own CROSS JOIN recordings r"
            f" ON r.id = own.recording_id{build_where(conditions)} GROUP BY 1, 2, 3",
            values,
        )
    ]


class CoverageCache:
    """Remembers when any system was recorded, until the index changes."""

    def __init__(self) -> None:
        self._data_version = None
        self._hours: list[HourCoverage] = []
        self._silences: list[tuple[float, float]] = []

    def load(
        self, connection: sqlite3.Connection
    ) -> tuple[list[HourCoverage], list[tuple[float, float]]]:
        """Return the covered hours, and the long silences between them."""
        data_version = connection.execute("PRAGMA data_version").fetchone()[0]
        if data_version != self._data_version:
            self._hours = _load_covered_hours(connection)
            self._silences = find_scanner_silences(self._hours)
            self._data_version = data_version
        return self._hours, self._silences


def _load_covered_hours(connection: sqlite3.Connection) -> list[HourCoverage]:
    day_seconds: dict[str, int] = {}
    hours = []
    for first_started_at, end_offset in connection.execute(
        "SELECT MIN(started_at), MAX(substr(started_at, 15, 2) * 60"
        " + substr(started_at, 18, 2) + IFNULL(duration, 0))"
        " FROM recordings GROUP BY substr(started_at, 1, 13)"
    ):
        first_start = convert_to_seconds(first_started_at, day_seconds)
        hours.append(
            HourCoverage(
                first_started_at[:10],
                int(first_started_at[11:13]),
                first_start,
                first_start - first_start % 3600 + end_offset,
            )
        )
    return hours


def load_details(
    connection: sqlite3.Connection,
    subject: Subject,
    filters: Filters,
    coverage_cache: Optional[CoverageCache] = None,
) -> SubjectDetails:
    details = SubjectDetails(subject)
    source, values = build_subject_source(subject, filters)

    day_seconds: dict[str, int] = {}
    heard_hours: set[tuple[str, int]] = set()
    spans: list[tuple[float, float]] = []
    started_at = ""
    for started_at, duration in connection.execute(
        f"SELECT r.started_at, r.duration{source} ORDER BY r.started_at", values
    ):
        day, hour = started_at[:10], int(started_at[11:13])
        start = convert_to_seconds(started_at, day_seconds)
        spans.append((start, start + (duration or 0)))
        heard_hours.add((day, hour))
        details.first_heard = details.first_heard or started_at
        details.recordings += 1
        details.airtime += duration or 0
        details.recordings_per_day[day] += 1
        # Day 1 of the calendar behind these seconds was a Monday.
        weekday = (day_seconds[day] // SECONDS_PER_DAY - 1) % 7
        details.recordings_per_weekday_hour[weekday, hour] += 1
    details.last_heard = started_at

    covered_hours, scanner_silences = (coverage_cache or CoverageCache()).load(connection)
    details.usual_hours = calculate_usual_hours(
        heard_hours,
        (
            (covered.day, covered.hour)
            for covered in covered_hours
            if (filters.first_day or covered.day) <= covered.day
            <= (filters.last_day or covered.day)
        ),
    )
    if subject.kind == "talkgroup":
        details.bursts = summarize_bursts(spans, scanner_silences)

    if subject.kind == "talkgroup":
        details.name = find_talkgroup_name(connection, subject, filters)
        related_source = source.replace(
            " FROM recordings r",
            " FROM recordings r CROSS JOIN recording_radios other"
            " ON other.recording_id = r.id",
        )
        related_rows = (
            (Subject("radio", subject.system, radio, None, bool(is_alias)), *others)
            for radio, is_alias, *others in connection.execute(
                "SELECT other.radio, other.is_alias, MAX(other.name), COUNT(*),"
                f" MIN(r.started_at), MAX(r.started_at){related_source} GROUP BY 1, 2",
                values,
            )
        )
    else:
        details.name = (
            connection.execute(f"SELECT MAX(own.name){source}", values).fetchone()[0] or ""
        )
        related_rows = (
            (talkgroup, find_talkgroup_name(connection, talkgroup, filters), *others)
            for talkgroup, *others in (
                (Subject("talkgroup", subject.system, tgid, frequency_hz), *others)
                for tgid, frequency_hz, *others in connection.execute(
                    f"SELECT r.tgid, {CHANNEL_FREQUENCY_SQL}, COUNT(*),"
                    f" MIN(r.started_at), MAX(r.started_at){source} GROUP BY 1, 2",
                    values,
                ).fetchall()
            )
        )

    details.related = sorted(
        (
            RelatedRow(other, name, count, count / details.recordings, first, last)
            for other, name, count, first, last in related_rows
        ),
        key=lambda row: -row.recordings,
    )
    return details


def load_recordings(
    connection: sqlite3.Connection,
    subject: Subject,
    filters: Filters,
    older_than: Optional[RecordingRow] = None,
    limit: int = RECORDINGS_PER_PAGE,
) -> list[RecordingRow]:
    """Return one page of recordings, newest first, continuing after older_than."""
    source, values = build_subject_source(subject, filters)
    if older_than is not None:
        source += " AND (r.started_at, r.id) < (?, ?)"
        values = values + [older_than.started_at, older_than.recording_id]
    rows = connection.execute(
        "SELECT r.id, r.started_at, r.duration, r.tgid, r.frequency_hz, r.channel"
        f"{source} ORDER BY r.started_at DESC, r.id DESC LIMIT ?",
        values + [limit],
    ).fetchall()

    page = []
    for recording_id, started_at, duration, tgid, frequency_hz, channel in rows:
        # Prefer a file that still exists.
        path, is_missing = connection.execute(
            "SELECT path, missing FROM files WHERE recording_id = ?"
            " ORDER BY missing, path LIMIT 1",
            (recording_id,),
        ).fetchone() or ("", 1)
        radios = ", ".join(
            f"{name} ({radio})" if name else radio
            for radio, name in connection.execute(
                "SELECT radio, name FROM recording_radios WHERE recording_id = ?",
                (recording_id,),
            )
        )
        page.append(
            RecordingRow(
                recording_id, started_at, duration, tgid or format_frequency(frequency_hz),
                channel, radios, path, bool(is_missing),
            )
        )
    return page


def iter_all_recordings(
    connection: sqlite3.Connection, subject: Subject, filters: Filters
) -> Iterator[RecordingRow]:
    last_row = None
    while True:
        page = load_recordings(connection, subject, filters, last_row, limit=5000)
        yield from page
        if len(page) < 5000:
            return
        last_row = page[-1]
