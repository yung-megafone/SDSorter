"""
SQLite index of scanner recordings.

Reads WAV metadata, stores one row per recording and one per file, and answers
folder summaries. Recordings are only ever opened for reading. This module has
no GUI imports.

Metadata offsets come from the MIT-licensed wavparse package of
https://github.com/Bearcatter/bearcatter
"""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import struct
import threading
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Iterator, NamedTuple, Optional, Sequence

from sdsorter_names import NameRule, apply_rules, apply_rules_to_index
from sdsorter_transcripts import (
    attach_transcripts,
    create_transcript_store,
    find_transcript_store,
)

INDEX_FILENAME = "sdsorter_index.db"
SCHEMA_VERSION = 3
FILES_PER_COMMIT = 1000

SCHEMA_SQL = """
CREATE TABLE recordings (
  id INTEGER PRIMARY KEY,
  content_key TEXT NOT NULL UNIQUE,
  started_at TEXT NOT NULL,        -- local time, from filename
  day TEXT NOT NULL,               -- YYYY-MM-DD
  hour INTEGER NOT NULL,           -- 0-23
  weekday INTEGER NOT NULL,        -- 0 = Monday
  duration REAL,
  system TEXT NOT NULL, system_type TEXT, department TEXT,
  channel TEXT, site TEXT, favorites TEXT,
  tgid TEXT NOT NULL DEFAULT '',   -- empty for conventional recordings
  frequency_hz INTEGER, tone_nac TEXT, comment TEXT
);
CREATE TABLE files (
  path TEXT PRIMARY KEY,
  recording_id INTEGER NOT NULL REFERENCES recordings(id),
  size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  missing INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE recording_radios (
  recording_id INTEGER NOT NULL REFERENCES recordings(id),
  radio TEXT NOT NULL,             -- numeric UID, or alias
  is_alias INTEGER NOT NULL DEFAULT 0,
  name TEXT NOT NULL DEFAULT '',   -- name shown by the scanner for a numeric UID
  PRIMARY KEY (recording_id, radio, is_alias)
) WITHOUT ROWID;
CREATE TABLE skipped_files (
  path TEXT PRIMARY KEY,
  reason TEXT NOT NULL
);
CREATE INDEX idx_rec_tg ON recordings(system, tgid, started_at, duration);
CREATE INDEX idx_rec_freq ON recordings(system, frequency_hz, started_at);
CREATE INDEX idx_rec_time ON recordings(started_at, duration);
CREATE INDEX idx_radio ON recording_radios(radio, is_alias, recording_id);
CREATE INDEX idx_files_recording ON files(recording_id);
"""

# Version 2 adds name rules. A raw_ column holds the name from the recording if
# a rule changed it, and is NULL otherwise.
NAME_RULES_SCHEMA_SQL = """
ALTER TABLE recordings ADD COLUMN raw_system TEXT;
ALTER TABLE recordings ADD COLUMN raw_department TEXT;
ALTER TABLE recordings ADD COLUMN raw_channel TEXT;
CREATE TABLE index_state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# Version 3 adds channel_hz: the frequency if it is part of what identifies the
# channel, otherwise NULL. Conventional channels have no TGID, and repeaters of
# "OneFrequency" systems often share one, such as TGID 1. On trunked systems the
# frequency changes from one recording to the next.
CHANNEL_SCHEMA_SQL = """
ALTER TABLE recordings ADD COLUMN channel_hz INTEGER;
UPDATE recordings SET channel_hz = frequency_hz
  WHERE tgid = '' OR system_type LIKE '%OneFrequency';
DROP INDEX idx_rec_tg;
DROP INDEX idx_rec_freq;
CREATE INDEX idx_rec_tg ON recordings(system, tgid, channel_hz, started_at, duration);
"""

SCHEMA_UPGRADES = (SCHEMA_SQL, NAME_RULES_SCHEMA_SQL, CHANNEL_SCHEMA_SQL)


# ------------------------------------------------------------
# WAV metadata
# ------------------------------------------------------------

class Radio(NamedTuple):
    """A radio heard on a recording. identifier is a numeric UID, or a name."""

    identifier: str
    is_alias: bool = False
    name: str = ""


@dataclass
class RecordingMetadata:
    system: str
    system_type: str
    department: str
    channel: str
    site: str
    favorites: str
    tone_nac: str
    comment: str
    tgid: str
    frequency_hz: Optional[int]
    radios: list[Radio]
    duration: Optional[float]
    list_chunk: bytes = field(repr=False)
    unid_chunk: bytes = field(repr=False)
    data_bytes: int = 0


def decode_field(raw: bytes) -> str:
    """Decode up to the first NUL; later bytes can be left from another recording."""
    return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace").strip()


def strip_prefix(value: str, prefix: str) -> str:
    return value[len(prefix):].strip() if value.startswith(prefix) else ""


def normalize_identifier(value: str) -> str:
    """Convert hex IDs such as '2328h' to decimal text; leave other forms alone."""
    if re.fullmatch(r"[0-9A-Fa-f]+h", value):
        return str(int(value[:-1], 16))
    return value


def parse_unit_field(raw: str) -> tuple[str, str]:
    """Return (uid, name) for one unit ID field. At most one is non-empty."""
    if not raw.startswith("UID:"):
        return "", raw
    uid = normalize_identifier(strip_prefix(raw, "UID:"))
    if uid.isdecimal():
        return (str(int(uid)) if int(uid) else ""), ""  # UID 0 is "not detected"
    return "", raw if uid else ""


def combine_radios(info_unit_text: str, unid_unit_text: str, binary_uid: int) -> list[Radio]:
    """
    Merge the two unit ID fields of one recording.

    A programmed name replaces the number in the text. binary_uid still holds
    the number of the radio in the unid field, or 0. A name in one field and a
    different number in the other are two radios and are not linked.
    """
    info_uid, info_name = parse_unit_field(info_unit_text)
    unid_uid, unid_name = parse_unit_field(unid_unit_text)

    # With no unid text, the binary number belongs to the only radio there is.
    named_by_binary = unid_name or ("" if unid_uid else info_name)
    radios: dict[tuple[str, bool], Radio] = {}

    def add(radio: Radio) -> None:
        key = (radio.identifier, radio.is_alias)
        if radio.identifier and (key not in radios or radio.name):
            radios[key] = radio

    add(Radio(info_uid))
    add(Radio(unid_uid))
    for name in (info_name, unid_name):
        if not name:
            continue
        if name == named_by_binary and binary_uid and str(binary_uid) != info_uid:
            add(Radio(str(binary_uid), name=name))
        else:
            add(Radio(name, is_alias=True))
    return list(radios.values())


def read_recording_metadata(path: str) -> RecordingMetadata:
    """Read one recording's metadata. Raises ValueError if it is not a WAV file."""
    info: dict[str, str] = {}
    list_chunk = unid = b""
    byte_rate = data_bytes = 0

    with open(path, "rb") as handle:
        file_size = os.fstat(handle.fileno()).st_size
        header = handle.read(12)
        if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            raise ValueError("Not a WAV file")
        while True:
            chunk_header = handle.read(8)
            if len(chunk_header) < 8:
                break
            chunk_id, size = chunk_header[:4], struct.unpack("<I", chunk_header[4:])[0]
            start = handle.tell()
            available = max(0, min(size, file_size - start))
            if chunk_id == b"LIST":
                body = handle.read(available)
                if body[:4] == b"INFO":
                    list_chunk = body
            elif chunk_id == b"unid":
                unid = handle.read(available)
            elif chunk_id == b"fmt ":
                body = handle.read(available)
                if len(body) >= 12:
                    byte_rate = struct.unpack("<I", body[8:12])[0]
            elif chunk_id == b"data":
                data_bytes = available
            handle.seek(start + size + (size & 1))

    position = 4
    while position + 8 <= len(list_chunk):
        length = struct.unpack("<I", list_chunk[position + 4:position + 8])[0]
        tag = list_chunk[position:position + 4].decode("latin-1")
        info[tag] = decode_field(list_chunk[position + 8:position + 8 + length])
        position += 8 + length + (length & 1)

    channel_fields = unid[195:260].split(b"\n")[0].split(b"\0")
    channel_id = (
        channel_fields[2].decode("latin-1").strip() if len(channel_fields) > 2 else ""
    )
    system_fields = unid[65:130].split(b"\0")
    system_type = (
        system_fields[3].decode("latin-1").strip() if len(system_fields) > 3 else ""
    )
    if not re.fullmatch(r"[A-Za-z][\w +./-]{2,}", system_type, re.ASCII):
        system_type = ""  # Some recordings have a garbled system block.

    named_frequency = re.fullmatch(r"(\d+\.\d+) ?MHz", info.get("INAM", ""))
    is_conventional = system_type.lower() == "conventional" or bool(named_frequency)

    tgid = normalize_identifier(strip_prefix(decode_field(unid[608:673]), "TGID:"))
    if not tgid and not is_conventional:
        for candidate in (channel_id, strip_prefix(info.get("ICMT", ""), "TGID:")):
            candidate = normalize_identifier(candidate)
            if re.fullmatch(r"\d+(-\d+)*", candidate):  # Rejects "ALL" and "Off".
                tgid = candidate
                break

    packed_frequency = unid[676:680].hex()
    frequency_hz = None
    if packed_frequency.isdecimal() and int(packed_frequency):
        frequency_hz = int(packed_frequency) * 100
    elif is_conventional and channel_id.isdecimal() and int(channel_id):
        frequency_hz = int(channel_id)
    elif named_frequency:
        frequency_hz = round(float(named_frequency.group(1)) * 1_000_000)

    return RecordingMetadata(
        system=info.get("IART", ""),
        system_type=system_type,
        department=info.get("IGNR", ""),
        channel=info.get("INAM", ""),
        site=decode_field(unid[260:325]),
        favorites=info.get("ISBJ", ""),
        tone_nac=info.get("ISRC", ""),
        comment=info.get("ICMT", ""),
        tgid=tgid,
        frequency_hz=frequency_hz,
        radios=combine_radios(
            info.get("ITCH", ""),
            decode_field(unid[707:718]),
            int.from_bytes(unid[812:816], "big"),
        ),
        duration=data_bytes / byte_rate if byte_rate else None,
        list_chunk=list_chunk,
        unid_chunk=unid,
        data_bytes=data_bytes,
    )


def find_channel_frequency(metadata: RecordingMetadata) -> Optional[int]:
    """Return the frequency if it helps identify the channel. See CHANNEL_SCHEMA_SQL."""
    if not metadata.tgid or metadata.system_type.lower().endswith("onefrequency"):
        return metadata.frequency_hz
    return None


def parse_start_time(recording_filename: str) -> datetime:
    """Read the start time from a name such as 2025-03-01_10-20-30_1.wav."""
    try:
        return datetime.strptime(recording_filename[:19], "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        raise ValueError("No start time in the filename") from None


def build_content_key(started_at: datetime, metadata: RecordingMetadata) -> str:
    """Identify a recording regardless of where its files are."""
    digest = hashlib.blake2b(digest_size=16)
    for part in (
        started_at.isoformat().encode(),
        metadata.list_chunk,
        metadata.unid_chunk,
        str(metadata.data_bytes).encode(),
    ):
        digest.update(struct.pack("<I", len(part)))
        digest.update(part)
    return digest.hexdigest()


# ------------------------------------------------------------
# Database access
# ------------------------------------------------------------

def open_index(database_path: Path) -> sqlite3.Connection:
    """Open the index for writing, creating it when needed."""
    database_path = Path(database_path)
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(database_path), timeout=30)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA cache_size = -65536")
        upgrade_schema(connection)
        create_transcript_store(database_path)
    except BaseException:
        connection.close()
        raise
    return connection


def read_schema_version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]


def upgrade_schema(connection: sqlite3.Connection) -> None:
    """Create the tables, or bring an index from an older version up to date."""
    if read_schema_version(connection) == SCHEMA_VERSION:
        return
    # Take the lock before looking again: another connection may be upgrading.
    connection.execute("BEGIN IMMEDIATE")
    version = read_schema_version(connection)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"The index has version {version}, but this program needs version"
            f" {SCHEMA_VERSION}. It was made by a newer SDSorter."
        )
    for schema_sql in SCHEMA_UPGRADES[version:]:
        for statement in schema_sql.split(";"):  # executescript() would commit.
            connection.execute(statement)
    connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    connection.commit()
    if version:
        update_statistics(connection)


def update_statistics(connection: sqlite3.Connection) -> None:
    """Help SQLite choose the right indexes."""
    connection.execute("PRAGMA analysis_limit = 1000")
    connection.execute("ANALYZE")
    connection.commit()


def needs_preparation(database_path: Path) -> bool:
    """Tell whether open_index() must run before the index can be read."""
    connection = sqlite3.connect(
        Path(database_path).resolve().as_uri() + "?mode=ro", uri=True, timeout=30
    )
    try:
        return (
            read_schema_version(connection) != SCHEMA_VERSION
            or not find_transcript_store(database_path).exists()
        )
    finally:
        connection.close()


def open_index_for_reading(database_path: Path) -> sqlite3.Connection:
    """
    Open a read-only connection. Each thread needs its own.

    The transcripts are available as the table "transcripts".
    """
    connection = sqlite3.connect(
        Path(database_path).resolve().as_uri() + "?mode=ro",
        uri=True,
        timeout=30,
        check_same_thread=False,  # Lets another thread call interrupt().
    )
    try:
        connection.execute("PRAGMA cache_size = -65536")
        attach_transcripts(connection, database_path)
    except BaseException:
        connection.close()
        raise
    return connection


def folder_path_range(folder: str) -> tuple[str, str]:
    """Return (first, end) so that first <= path < end selects files under folder."""
    prefix = folder if folder.endswith(os.sep) else folder + os.sep
    return prefix, prefix[:-1] + chr(ord(os.sep) + 1)


# ------------------------------------------------------------
# Scanning
# ------------------------------------------------------------

@dataclass
class ScanResults:
    folder: str
    files_found: int = 0
    unchanged_files: int = 0
    new_recordings: int = 0
    newly_missing_files: int = 0
    skipped_files: list[tuple[str, str]] = field(default_factory=list)
    was_cancelled: bool = False


def iter_wav_entries(folder: str, unreadable_folders: list[str]) -> Iterator[os.DirEntry]:
    """Yield WAV files below folder, noting folders that could not be listed."""
    pending_folders = [folder]
    while pending_folders:
        current_folder = pending_folders.pop()
        try:
            with os.scandir(current_folder) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        pending_folders.append(entry.path)
                    elif entry.name.lower().endswith(".wav") and entry.is_file():
                        yield entry
        except OSError as scan_error:
            unreadable_folders.append(f"{current_folder}: {scan_error}")


def count_wav_entries(
    folder: str,
    cancel_event: Optional[threading.Event] = None,
    count_callback: Optional[Callable[[int], None]] = None,
) -> int:
    count = 0
    for _ in iter_wav_entries(folder, []):
        count += 1
        if count % 5000 == 0:
            if count_callback is not None:
                count_callback(count)
            if cancel_event is not None and cancel_event.is_set():
                break
    return count


def store_recording(
    connection: sqlite3.Connection,
    path: str,
    size: int,
    mtime_ns: int,
    name_rules: Sequence[NameRule] = (),
) -> bool:
    """Index one file. Returns True if the recording was not known before."""
    started_at = parse_start_time(os.path.basename(path))
    metadata = read_recording_metadata(path)
    content_key = build_content_key(started_at, metadata)

    previous = connection.execute(
        "SELECT recording_id FROM files WHERE path = ?", (path,)
    ).fetchone()
    known = connection.execute(
        "SELECT id FROM recordings WHERE content_key = ?", (content_key,)
    ).fetchone()

    if known is not None:
        recording_id = known[0]
    else:
        original_names = (metadata.system, metadata.department, metadata.channel)
        system, department, channel = names = tuple(
            apply_rules(name_rules, field_name, name)
            for field_name, name in zip(("system", "department", "channel"), original_names)
        )
        recording_id = connection.execute(
            "INSERT INTO recordings (content_key, started_at, day, hour, weekday,"
            " duration, system, system_type, department, channel, site, favorites,"
            " tgid, frequency_hz, channel_hz, tone_nac, comment,"
            " raw_system, raw_department, raw_channel)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                content_key,
                started_at.isoformat(" "),
                started_at.date().isoformat(),
                started_at.hour,
                started_at.weekday(),
                metadata.duration,
                system,
                metadata.system_type,
                department,
                channel,
                metadata.site,
                metadata.favorites,
                metadata.tgid,
                metadata.frequency_hz,
                find_channel_frequency(metadata),
                metadata.tone_nac,
                metadata.comment,
                *(
                    original if original != name else None
                    for original, name in zip(original_names, names)
                ),
            ),
        ).lastrowid
        connection.executemany(
            "INSERT INTO recording_radios VALUES (?,?,?,?)",
            [
                (recording_id, radio.identifier, int(radio.is_alias), radio.name)
                for radio in metadata.radios
            ],
        )

    connection.execute(
        "INSERT INTO files (path, recording_id, size, mtime_ns) VALUES (?,?,?,?)"
        " ON CONFLICT(path) DO UPDATE SET recording_id = excluded.recording_id,"
        " size = excluded.size, mtime_ns = excluded.mtime_ns, missing = 0",
        (path, recording_id, size, mtime_ns),
    )

    # The file was replaced, for example after a partial copy was completed.
    if previous is not None and previous[0] != recording_id:
        still_used = connection.execute(
            "SELECT 1 FROM files WHERE recording_id = ?", previous
        ).fetchone()
        if still_used is None:
            connection.execute(
                "DELETE FROM recording_radios WHERE recording_id = ?", previous
            )
            connection.execute("DELETE FROM recordings WHERE id = ?", previous)

    return known is None


def scan_folder(
    database_path: Path,
    folder: str,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    count_callback: Optional[Callable[[int], None]] = None,
    name_rules: Sequence[NameRule] = (),
) -> ScanResults:
    """
    Add every recording below folder to the index.

    Unchanged files are skipped. Work is committed in batches, so a cancelled
    scan keeps what it finished. The whole index is updated first if name_rules
    differ from the rules it was built with. Files that are gone are marked missing only
    after a complete scan in which every folder could be read.
    """
    if not os.path.isdir(folder):
        raise FileNotFoundError(f"Folder does not exist: {folder}")
    folder = os.path.realpath(folder)

    def is_cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    def emit_log(message: str) -> None:
        if log_callback is not None:
            log_callback(message)

    results = ScanResults(folder=folder)
    total_files = count_wav_entries(folder, cancel_event, count_callback)
    path_range = folder_path_range(folder)
    unreadable_folders: list[str] = []

    connection = open_index(database_path)
    try:
        apply_rules_to_index(connection, list(name_rules))
        connection.execute("CREATE TEMP TABLE seen_files (path TEXT PRIMARY KEY) WITHOUT ROWID")

        for entry in iter_wav_entries(folder, unreadable_folders):
            if is_cancelled():
                results.was_cancelled = True
                break

            results.files_found += 1
            path = entry.path
            try:
                connection.execute("INSERT OR IGNORE INTO seen_files VALUES (?)", (path,))
                file_status = entry.stat()
                size, mtime_ns = file_status.st_size, file_status.st_mtime_ns
                known = connection.execute(
                    "SELECT size, mtime_ns, missing FROM files WHERE path = ?", (path,)
                ).fetchone()
                if known is not None and known[:2] == (size, mtime_ns):
                    results.unchanged_files += 1
                    if known[2]:
                        connection.execute(
                            "UPDATE files SET missing = 0 WHERE path = ?", (path,)
                        )
                elif store_recording(connection, path, size, mtime_ns, name_rules):
                    results.new_recordings += 1
            except (OSError, ValueError) as file_error:
                # ValueError includes names that cannot be stored as UTF-8.
                readable_path = os.fsencode(path).decode("utf-8", errors="replace")
                results.skipped_files.append((readable_path, str(file_error)))
                emit_log(f"SKIP {readable_path}: {file_error}")

            if results.files_found % FILES_PER_COMMIT == 0:
                connection.commit()
            if progress_callback is not None and (
                results.files_found % 100 == 0 or results.files_found == total_files
            ):
                progress_callback(
                    results.files_found, max(total_files, results.files_found), entry.name
                )

        connection.commit()
        if results.was_cancelled:
            return results

        for problem in unreadable_folders:
            emit_log(f"Could not read folder {problem}")

        connection.execute(
            "DELETE FROM skipped_files WHERE path >= ? AND path < ?", path_range
        )
        connection.executemany(
            "INSERT OR REPLACE INTO skipped_files VALUES (?,?)", results.skipped_files
        )
        if unreadable_folders or not os.path.isdir(folder):
            emit_log("Scan was incomplete, so no files were marked missing.")
        elif results.files_found == 0:
            # An unplugged card can leave an empty mount folder behind.
            emit_log("No WAV files found, so no files were marked missing.")
        else:
            results.newly_missing_files = connection.execute(
                "UPDATE files SET missing = 1 WHERE missing = 0"
                " AND path >= ? AND path < ?"
                " AND path NOT IN (SELECT path FROM seen_files)",
                path_range,
            ).rowcount
        connection.commit()
        update_statistics(connection)
    finally:
        connection.close()
    return results


# ------------------------------------------------------------
# Folder summary
# ------------------------------------------------------------

@dataclass
class FolderSummary:
    """Counts of the distinct recordings that have a file in one folder."""

    recordings: int = 0
    channels: Counter = field(default_factory=Counter)
    departments: Counter = field(default_factory=Counter)
    systems: Counter = field(default_factory=Counter)
    comments: Counter = field(default_factory=Counter)
    tones: Counter = field(default_factory=Counter)
    hours: Counter = field(default_factory=Counter)
    days: Counter = field(default_factory=Counter)
    # (system, TGID or frequency, channel name, count), most recordings first
    talkgroups: list[tuple[str, str, str, int]] = field(default_factory=list)
    # (system, UID or "", name, count), most recordings first
    radios: list[tuple[str, str, str, int]] = field(default_factory=list)


def format_frequency(frequency_hz: Optional[int]) -> str:
    return f"{frequency_hz / 1_000_000:.4f} MHz" if frequency_hz else ""


def format_talkgroup(tgid: str, channel_hz: Optional[int]) -> str:
    return " @ ".join(part for part in (tgid, format_frequency(channel_hz)) if part)


def summarize_folder(database_path: Path, folder: str) -> FolderSummary:
    """Summarize the recordings currently present below folder."""
    summary = FolderSummary()
    connection = open_index_for_reading(database_path)
    try:
        connection.execute("CREATE TEMP TABLE selected (id INTEGER PRIMARY KEY)")
        connection.execute(
            "INSERT OR IGNORE INTO selected SELECT recording_id FROM files"
            " WHERE missing = 0 AND path >= ? AND path < ?",
            folder_path_range(os.path.realpath(folder)),
        )
        summary.recordings = connection.execute(
            "SELECT COUNT(*) FROM selected"
        ).fetchone()[0]

        talkgroup_names: dict[tuple, Counter] = defaultdict(Counter)
        rows = connection.execute(
            "SELECT system, department, channel, comment, tone_nac, tgid,"
            " channel_hz, COUNT(*)"
            " FROM selected CROSS JOIN recordings USING (id)"
            " GROUP BY 1, 2, 3, 4, 5, 6, 7"
        )
        for (system, department, channel, comment, tone, tgid, channel_hz,
             count) in rows:
            for counter, value in (
                (summary.systems, system),
                (summary.departments, department),
                (summary.channels, channel),
                (summary.comments, comment),
                (summary.tones, tone),
            ):
                if value:
                    counter[value] += count
            if tgid or channel_hz:
                key = (system, format_talkgroup(tgid, channel_hz))
                talkgroup_names[key][channel] += count

        for day, hour, count in connection.execute(
            "SELECT day, hour, COUNT(*) FROM selected"
            " CROSS JOIN recordings USING (id) GROUP BY 1, 2"
        ):
            summary.hours[hour] += count
            summary.days[date.fromisoformat(day)] += count

        summary.talkgroups = sorted(
            (
                (*key, choose_display_name(names), sum(names.values()))
                for key, names in talkgroup_names.items()
            ),
            key=lambda row: -row[-1],
        )

        radio_names: dict[tuple, Counter] = defaultdict(Counter)
        for system, radio, is_alias, name, count in connection.execute(
            "SELECT system, radio, is_alias, name, COUNT(*)"
            " FROM selected CROSS JOIN recording_radios ON recording_id = selected.id"
            " CROSS JOIN recordings ON recordings.id = selected.id"
            " GROUP BY 1, 2, 3, 4"
        ):
            radio_names[system, radio, is_alias][name] += count
        summary.radios = sorted(
            (
                (
                    system,
                    "" if is_alias else radio,
                    radio if is_alias else choose_display_name(names),
                    sum(names.values()),
                )
                for (system, radio, is_alias), names in radio_names.items()
            ),
            key=lambda row: -row[-1],
        )
    finally:
        connection.close()
    return summary


def choose_display_name(names: Counter) -> str:
    """Return the most common non-empty name."""
    return next((name for name, _ in names.most_common() if name), "")
