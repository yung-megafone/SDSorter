
#!/usr/bin/env python3
"""
SDSorter GUI v0.4.2

Desktop utility for:
- Sorting Uniden SDS100-style scanner recordings into YYYY/MM/DD folders
- Indexing the metadata stored in WAV headers
- Exporting summary reports to CSV

Design goals:
- Descriptive function and variable names
- Background threads for long-running work
- Queue-based GUI updates so the interface stays responsive
- Cooperative cancel support for sort and analysis jobs
- Packaging-friendly structure for later PyInstaller builds

Optional dependencies:
    py -m pip install customtkinter matplotlib
"""

from __future__ import annotations

import csv
import errno
import filecmp
import functools
import json
import os
import queue
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Iterable, Optional

import sdsorter_explorer
import sdsorter_index
import sdsorter_names

try:
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
    MATPLOTLIB_AVAILABLE = True
except Exception:
    FigureCanvasTkAgg = None  # type: ignore
    Figure = None  # type: ignore
    MATPLOTLIB_AVAILABLE = False

# ------------------------------------------------------------
# Optional UI layer: CustomTkinter if available, tkinter fallback if not
# ------------------------------------------------------------
try:
    import customtkinter as ctk
    from tkinter import filedialog, messagebox
    USING_CUSTOMTKINTER = True
except Exception:
    import tkinter as ctk  # type: ignore
    from tkinter import filedialog, messagebox, ttk
    USING_CUSTOMTKINTER = False


APP_NAME = "SDSorter"
APP_VERSION = "v0.4.2"
APP_SUBTITLE = "Scanner sorting and RIFF metadata analysis"

APPLICATION_SETTINGS_FILENAME = "sdsorter_settings.json"
APPLICATION_ERROR_LOG_FILENAME = "sdsorter_errors.log"
DATA_DIRECTORY_ENVIRONMENT_VARIABLE = "SDSORTER_DATA_DIR"

WINDOWS_ERROR_NOT_SAME_DEVICE = 17
ALL_YEARS_LABEL = "All years"

SDS_RECORDING_FILENAME_DATE_REGEX = re.compile(
    r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})_"
)

# ------------------------------------------------------------
# Data models
# ------------------------------------------------------------

@dataclass
class SortOperationOptions:
    source_directory_path: Path
    destination_directory_path: Path
    move_files_instead_of_copying: bool = False
    perform_dry_run_only: bool = False
    mark_destination_files_readonly: bool = False
    skip_individual_file_errors: bool = True
    date_source_mode: str = "filename"
    allowed_file_extensions: tuple[str, ...] = (".wav",)


@dataclass
class SortOperationResults:
    processed_file_count: int = 0
    error_count: int = 0
    already_sorted_count: int = 0
    renamed_count: int = 0
    was_cancelled: bool = False
    was_dry_run: bool = False

    def describe_counts(self) -> str:
        """Return the counts as one line for the log and status label."""
        renamed_text = "would be renamed" if self.was_dry_run else "renamed"
        return (
            f"{self.processed_file_count:,} files · "
            f"{self.already_sorted_count:,} already sorted · "
            f"{self.renamed_count:,} {renamed_text} · "
            f"{self.error_count:,} errors"
        )


@dataclass
class AnalysisOperationResults:
    analyzed_root_directory: str
    total_wav_files_found: int
    successfully_parsed_wav_files: int
    skipped_or_failed_wav_files: int
    channel_name_counts: Counter
    region_name_counts: Counter
    system_name_counts: Counter
    hourly_activity_counts: Counter
    comment_field_counts: Counter
    source_field_counts: Counter
    unit_identifier_counts: Counter
    daily_activity_counts: Counter
    unique_recordings: int = 0
    new_recordings: int = 0
    newly_missing_files: int = 0
    talkgroup_counts: Counter = field(default_factory=Counter)
    # (system, TGID or frequency, channel name, count)
    talkgroup_rows: list[tuple[str, str, str, int]] = field(default_factory=list)
    # (system, UID, name, count)
    radio_rows: list[tuple[str, str, str, int]] = field(default_factory=list)
    skipped_files: list[tuple[str, str]] = field(default_factory=list)


# ------------------------------------------------------------
# Sorter backend
# ------------------------------------------------------------

def extract_recording_date_from_filename(recording_filename: str) -> Optional[datetime]:
    """
    Extract a date from an SDS-style filename.

    Expected format:
        yyyy-mm-dd_hh-mm-ss.wav
    """
    filename_match = SDS_RECORDING_FILENAME_DATE_REGEX.search(recording_filename)
    if filename_match is None:
        return None

    try:
        return datetime(
            int(filename_match.group("year")),
            int(filename_match.group("month")),
            int(filename_match.group("day")),
        )
    except Exception:
        return None


def choose_recording_date_for_sorting(
    source_file_path: Path,
    date_source_mode: str,
) -> datetime:
    """
    Select the date used to bucket the file into YYYY/MM/DD folders.

    date_source_mode:
        - 'filename' -> parse from filename
        - 'mtime'    -> use file modification time
    """
    if date_source_mode == "filename":
        parsed_filename_date = extract_recording_date_from_filename(source_file_path.name)
        if parsed_filename_date is not None:
            return parsed_filename_date
        raise ValueError(f"No valid date found in filename: {source_file_path.name}")

    return datetime.fromtimestamp(source_file_path.stat().st_mtime)


def build_destination_directory_for_recording_date(
    destination_root_directory: Path,
    recording_date: datetime,
) -> Path:
    """Return destination root / YYYY / MM / DD."""
    return (
        destination_root_directory
        / recording_date.strftime("%Y")
        / recording_date.strftime("%m")
        / recording_date.strftime("%d")
    )


def apply_readonly_attribute_to_file(destination_file_path: Path) -> None:
    """Remove write permissions from the destination file."""
    existing_mode = destination_file_path.stat().st_mode
    destination_file_path.chmod(
        existing_mode & ~stat.S_IWUSR & ~stat.S_IWGRP & ~stat.S_IWOTH
    )


def iter_matching_source_files(
    source_root_directory: Path,
    allowed_file_extensions: list[str],
) -> Iterable[Path]:
    """Yield matching files recursively without preloading the whole tree."""
    normalized_extension_set = {extension.lower() for extension in allowed_file_extensions}

    for candidate_path in source_root_directory.rglob("*"):
        if candidate_path.is_file() and (
            not normalized_extension_set
            or candidate_path.suffix.lower() in normalized_extension_set
        ):
            yield candidate_path


def count_matching_source_files(
    source_root_directory: Path,
    allowed_file_extensions: list[str],
    progress_callback: Optional[Callable[[int], None]] = None,
) -> int:
    """Count matching source files for progress reporting."""
    matching_file_count = 0
    normalized_extension_set = {extension.lower() for extension in allowed_file_extensions}
    last_progress_callback_at = 0.0

    for candidate_path in source_root_directory.rglob("*"):
        if candidate_path.is_file() and (
            not normalized_extension_set
            or candidate_path.suffix.lower() in normalized_extension_set
        ):
            matching_file_count += 1

            if progress_callback is not None:
                now = time.perf_counter()
                if now - last_progress_callback_at > 0.1:
                    last_progress_callback_at = now
                    progress_callback(matching_file_count)

    if progress_callback is not None:
        progress_callback(matching_file_count)

    return matching_file_count


def files_have_identical_content(first_path: Path, second_path: Path) -> bool:
    """Compare two files byte for byte."""
    # Clear the cache: filecmp trusts size and mtime, which is not enough
    # before deleting a recording.
    filecmp.clear_cache()
    return filecmp.cmp(str(first_path), str(second_path), shallow=False)


def choose_collision_safe_destination(
    source_file_path: Path,
    destination_day_directory: Path,
    planned_destinations: Optional[dict[str, Path]] = None,
) -> tuple[Path, bool]:
    """
    Find a destination that never overwrites a different recording.

    Tries name.wav, name_1.wav, name_2.wav and so on. planned_destinations maps
    destinations a dry run has already handed out to their source files.

    Returns:
        destination_path, identical_file_is_already_there
    """
    suffix_number = 0
    while True:
        candidate_name = source_file_path.name
        if suffix_number:
            candidate_name = (
                f"{source_file_path.stem}_{suffix_number}{source_file_path.suffix}"
            )
        candidate_path = destination_day_directory / candidate_name

        existing_file_path: Optional[Path] = None
        if os.path.lexists(candidate_path):
            existing_file_path = candidate_path
        elif planned_destinations is not None:
            existing_file_path = planned_destinations.get(
                os.path.normcase(str(candidate_path))
            )

        if existing_file_path is None:
            return candidate_path, False

        if existing_file_path.is_file() and files_have_identical_content(
            source_file_path, existing_file_path
        ):
            return candidate_path, True

        suffix_number += 1


def rename_without_overwriting(source_path: Path, destination_path: Path) -> None:
    """Rename within one filesystem, raising FileExistsError if the name is taken."""
    if os.name == "nt":
        os.rename(source_path, destination_path)  # Windows refuses to overwrite.
        return

    if not source_path.is_symlink():
        try:
            os.link(source_path, destination_path)
        except FileExistsError:
            raise
        except OSError:
            pass  # Different filesystem, or no hard links (FAT, exFAT).
        else:
            os.unlink(source_path)
            return

    if os.path.lexists(destination_path):
        raise FileExistsError(f"Destination already exists: {destination_path}")
    os.rename(source_path, destination_path)


def copy_without_overwriting(source_path: Path, destination_path: Path) -> None:
    """Copy through a temporary file so a partial copy never gets the final name."""
    temporary_handle, temporary_name = tempfile.mkstemp(
        prefix=".sdsorter_", suffix=".tmp", dir=str(destination_path.parent)
    )
    os.close(temporary_handle)
    temporary_path = Path(temporary_name)
    try:
        shutil.copy2(str(source_path), str(temporary_path))
        rename_without_overwriting(temporary_path, destination_path)
    finally:
        if temporary_path.exists():
            temporary_path.chmod(stat.S_IWUSR | stat.S_IRUSR)
            temporary_path.unlink()


def remove_verified_source_file(source_path: Path, destination_path: Path) -> None:
    """Delete a source only when a separate, byte-identical copy exists."""
    if os.path.samefile(source_path, destination_path):
        return
    if not files_have_identical_content(source_path, destination_path):
        raise OSError(f"Copy does not match the source; source kept: {source_path}")
    source_path.unlink()


def move_without_overwriting(source_path: Path, destination_path: Path) -> None:
    """Move a file, verifying the copy first when crossing filesystems."""
    try:
        rename_without_overwriting(source_path, destination_path)
        return
    except FileExistsError:
        raise
    except OSError as rename_error:
        if rename_error.errno != errno.EXDEV and getattr(
            rename_error, "winerror", None
        ) != WINDOWS_ERROR_NOT_SAME_DEVICE:
            raise

    copy_without_overwriting(source_path, destination_path)
    remove_verified_source_file(source_path, destination_path)


def run_sort_operation(
    sort_options: SortOperationOptions,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    scan_progress_callback: Optional[Callable[[int], None]] = None,
) -> SortOperationResults:
    """
    Sort matching files into YYYY/MM/DD folders without overwriting anything.

    A file whose identical copy is already in place counts as already sorted.
    A different file with the same name is saved as name_1, name_2 and so on.
    """
    if not sort_options.source_directory_path.is_dir():
        raise FileNotFoundError(
            f"Source directory does not exist: {sort_options.source_directory_path}"
        )

    is_dry_run = sort_options.perform_dry_run_only
    is_move = sort_options.move_files_instead_of_copying
    if not is_dry_run:
        sort_options.destination_directory_path.mkdir(parents=True, exist_ok=True)

    total_matching_files = count_matching_source_files(
        sort_options.source_directory_path,
        list(sort_options.allowed_file_extensions),
        progress_callback=scan_progress_callback,
    )

    sort_results = SortOperationResults(was_dry_run=is_dry_run)
    planned_destinations: Optional[dict[str, Path]] = {} if is_dry_run else None
    log_prefix = "[DRY RUN] " if is_dry_run else ""

    def emit_sort_log(log_message: str) -> None:
        if log_callback is not None:
            log_callback(log_message)

    emit_sort_log(f"Found {total_matching_files:,} files. Starting processing...")

    for source_file_path in iter_matching_source_files(
        sort_options.source_directory_path,
        list(sort_options.allowed_file_extensions),
    ):
        if cancel_event is not None and cancel_event.is_set():
            emit_sort_log("Sort operation cancelled by user.")
            sort_results.was_cancelled = True
            return sort_results

        try:
            selected_recording_date = choose_recording_date_for_sorting(
                source_file_path,
                sort_options.date_source_mode,
            )

            destination_day_directory = build_destination_directory_for_recording_date(
                sort_options.destination_directory_path,
                selected_recording_date,
            )
            if not is_dry_run:
                destination_day_directory.mkdir(parents=True, exist_ok=True)

            destination_file_path, is_already_sorted = choose_collision_safe_destination(
                source_file_path,
                destination_day_directory,
                planned_destinations,
            )

            if planned_destinations is not None:
                planned_destinations.setdefault(
                    os.path.normcase(str(destination_file_path)), source_file_path
                )
            elif is_already_sorted:
                if is_move:
                    remove_verified_source_file(source_file_path, destination_file_path)
            else:
                if is_move:
                    move_without_overwriting(source_file_path, destination_file_path)
                else:
                    copy_without_overwriting(source_file_path, destination_file_path)

                if sort_options.mark_destination_files_readonly:
                    apply_readonly_attribute_to_file(destination_file_path)

            if is_already_sorted:
                sort_results.already_sorted_count += 1
            elif destination_file_path.name != source_file_path.name:
                sort_results.renamed_count += 1
                emit_sort_log(
                    f"{log_prefix}Name already used by a different file: "
                    f"{source_file_path} -> {destination_file_path.name}"
                )

        except Exception as sort_exception:
            sort_results.error_count += 1
            if not sort_options.skip_individual_file_errors:
                raise
            emit_sort_log(f"ERROR {source_file_path}: {sort_exception}")

        sort_results.processed_file_count += 1

        if is_dry_run and sort_results.processed_file_count % 100 == 0:
            emit_sort_log(
                f"[DRY RUN] {'MOVE' if is_move else 'COPY'} preview: "
                f"{sort_results.processed_file_count:,}/{total_matching_files:,} files checked..."
            )

        if progress_callback is not None and (
            sort_results.processed_file_count == total_matching_files
            or sort_results.processed_file_count % 25 == 0
        ):
            progress_callback(
                sort_results.processed_file_count,
                total_matching_files,
                source_file_path.name,
            )

    return sort_results


# ------------------------------------------------------------
# Analysis backend
# ------------------------------------------------------------

def extract_recording_datetime_from_filename(recording_filename: str) -> Optional[datetime]:
    """
    Extract full datetime from an SDS-style recording filename.

    Expected format:
        yyyy-mm-dd_hh-mm-ss.wav, with an optional _1, _2 collision suffix
    """
    try:
        return datetime.strptime(recording_filename[:19], "%Y-%m-%d_%H-%M-%S")
    except ValueError:
        return None


def build_daily_activity_heatmap_matrix(
    daily_activity_counts: Counter,
    selected_year: Optional[int] = None,
) -> list[list[int]]:
    """
    Build a 12 x 31 matrix for a GitHub-style day-of-year view.

    Without selected_year, the same calendar day is added up across years.

    Rows = months Jan..Dec
    Cols = days 1..31
    Values = number of recordings seen on that calendar day
    """
    heatmap_matrix = [[0 for _ in range(31)] for _ in range(12)]

    for date_value, activity_count in daily_activity_counts.items():
        if selected_year is not None and date_value.year != selected_year:
            continue
        month_index = date_value.month - 1
        day_index = date_value.day - 1
        if 0 <= month_index < 12 and 0 <= day_index < 31:
            heatmap_matrix[month_index][day_index] += activity_count

    return heatmap_matrix


def format_identity_label(identifier: str, name: str, system: str) -> str:
    """Label a talkgroup or radio, e.g. '9000 Dispatch [County]'."""
    return " ".join(
        part for part in (identifier, name, f"[{system}]" if system else "") if part
    )


def run_analysis_operation(
    analysis_root_directory: str,
    progress_callback: Optional[Callable[[int, int, str], None]] = None,
    log_callback: Optional[Callable[[str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    scan_progress_callback: Optional[Callable[[int], None]] = None,
    index_database_path: Optional[Path] = None,
) -> AnalysisOperationResults:
    """
    Bring the index up to date for a folder, then summarize that folder.

    Several files holding the same recording count once in every total except
    the file counts.
    """
    if index_database_path is None:
        index_database_path = get_application_index_file_path()

    scan_results = sdsorter_index.scan_folder(
        index_database_path,
        analysis_root_directory,
        progress_callback=progress_callback,
        log_callback=log_callback,
        cancel_event=cancel_event,
        count_callback=scan_progress_callback,
        name_rules=sdsorter_names.load_name_rules(
            index_database_path.with_name(sdsorter_names.NAME_RULES_FILENAME)
        ),
    )
    if scan_results.was_cancelled:
        raise RuntimeError("Analysis cancelled by user.")

    summary = sdsorter_index.summarize_folder(
        index_database_path, analysis_root_directory
    )
    skipped_file_count = len(scan_results.skipped_files)

    return AnalysisOperationResults(
        analyzed_root_directory=analysis_root_directory,
        total_wav_files_found=scan_results.files_found,
        successfully_parsed_wav_files=scan_results.files_found - skipped_file_count,
        skipped_or_failed_wav_files=skipped_file_count,
        channel_name_counts=summary.channels,
        region_name_counts=summary.departments,
        system_name_counts=summary.systems,
        hourly_activity_counts=summary.hours,
        comment_field_counts=summary.comments,
        source_field_counts=summary.tones,
        unit_identifier_counts=Counter(
            {
                format_identity_label(uid, name, system): count
                for system, uid, name, count in summary.radios
            }
        ),
        daily_activity_counts=summary.days,
        unique_recordings=summary.recordings,
        new_recordings=scan_results.new_recordings,
        newly_missing_files=scan_results.newly_missing_files,
        talkgroup_counts=Counter(
            {
                format_identity_label(talkgroup, name, system): count
                for system, talkgroup, name, count in summary.talkgroups
            }
        ),
        talkgroup_rows=summary.talkgroups,
        radio_rows=summary.radios,
        skipped_files=scan_results.skipped_files,
    )


def write_rows_to_csv_file(
    output_file_path: str, column_headers: list[str], rows: Iterable[tuple]
) -> None:
    with open(output_file_path, "w", newline="", encoding="utf-8") as csv_file_handle:
        csv_writer = csv.writer(csv_file_handle)
        csv_writer.writerow(column_headers)
        csv_writer.writerows(rows)


def write_counter_to_csv_file(
    output_file_path: str,
    first_column_header: str,
    counter_values: Counter,
) -> None:
    """Write a Counter to CSV."""
    with open(output_file_path, "w", newline="", encoding="utf-8") as csv_file_handle:
        csv_writer = csv.writer(csv_file_handle)
        csv_writer.writerow([first_column_header, "Count"])
        for item_name, item_count in counter_values.most_common():
            csv_writer.writerow([item_name, item_count])


def export_analysis_results_to_csv_files(
    analysis_results: AnalysisOperationResults,
    export_output_directory: str,
) -> list[str]:
    """Export all analysis outputs to CSV/TXT files."""
    os.makedirs(export_output_directory, exist_ok=True)

    written_export_paths: list[str] = []

    export_mapping = {
        "channels.csv": ("Channel", analysis_results.channel_name_counts),
        "regions.csv": ("Region", analysis_results.region_name_counts),
        "systems.csv": ("System", analysis_results.system_name_counts),
        "comments.csv": ("Comment", analysis_results.comment_field_counts),
        "sources.csv": ("Source", analysis_results.source_field_counts),
    }

    for export_filename, (column_header, counter_values) in export_mapping.items():
        export_path = os.path.join(export_output_directory, export_filename)
        write_counter_to_csv_file(export_path, column_header, counter_values)
        written_export_paths.append(export_path)

    for export_filename, column_headers, rows in (
        (
            "talkgroups.csv",
            ["System", "TGID or frequency", "Channel", "Count"],
            analysis_results.talkgroup_rows,
        ),
        ("uids.csv", ["System", "UID", "Name", "Count"], analysis_results.radio_rows),
        ("skipped_files.csv", ["File", "Reason"], analysis_results.skipped_files),
    ):
        export_path = os.path.join(export_output_directory, export_filename)
        write_rows_to_csv_file(export_path, column_headers, rows)
        written_export_paths.append(export_path)

    hourly_export_path = os.path.join(export_output_directory, "hourly_activity.csv")
    with open(hourly_export_path, "w", newline="", encoding="utf-8") as hourly_csv_handle:
        csv_writer = csv.writer(hourly_csv_handle)
        csv_writer.writerow(["Hour", "Count"])
        for hour_value in range(24):
            csv_writer.writerow(
                [f"{hour_value:02d}:00", analysis_results.hourly_activity_counts[hour_value]]
            )
    written_export_paths.append(hourly_export_path)

    daily_activity_export_path = os.path.join(export_output_directory, "daily_activity.csv")
    with open(daily_activity_export_path, "w", newline="", encoding="utf-8") as daily_csv_handle:
        csv_writer = csv.writer(daily_csv_handle)
        csv_writer.writerow(["Date", "Count"])
        for date_value, activity_count in sorted(analysis_results.daily_activity_counts.items()):
            csv_writer.writerow([date_value.isoformat(), activity_count])
    written_export_paths.append(daily_activity_export_path)

    summary_export_path = os.path.join(export_output_directory, "summary.txt")
    with open(summary_export_path, "w", encoding="utf-8") as summary_handle:
        summary_handle.write("Scanner Corpus Analysis Summary\n")
        summary_handle.write("==============================\n")
        summary_handle.write(f"Root: {analysis_results.analyzed_root_directory}\n")
        summary_handle.write(f"Total WAV files found: {analysis_results.total_wav_files_found}\n")
        summary_handle.write(
            f"Successfully parsed: {analysis_results.successfully_parsed_wav_files}\n"
        )
        summary_handle.write(f"Unique recordings: {analysis_results.unique_recordings}\n")
        summary_handle.write(
            f"Skipped / failed: {analysis_results.skipped_or_failed_wav_files}\n"
        )
    written_export_paths.append(summary_export_path)

    summary_json_export_path = os.path.join(export_output_directory, "summary.json")
    with open(summary_json_export_path, "w", encoding="utf-8") as json_handle:
        json.dump(
            {
                "root": analysis_results.analyzed_root_directory,
                "total_wav_files_found": analysis_results.total_wav_files_found,
                "successfully_parsed_wav_files": analysis_results.successfully_parsed_wav_files,
                "skipped_or_failed_wav_files": analysis_results.skipped_or_failed_wav_files,
                "unique_recordings": analysis_results.unique_recordings,
                "channels": dict(analysis_results.channel_name_counts),
                "regions": dict(analysis_results.region_name_counts),
                "systems": dict(analysis_results.system_name_counts),
                "comments": dict(analysis_results.comment_field_counts),
                "sources": dict(analysis_results.source_field_counts),
                "talkgroups": dict(analysis_results.talkgroup_counts),
                "unit_identifiers": dict(analysis_results.unit_identifier_counts),
                "hourly_activity": {str(hour): analysis_results.hourly_activity_counts[hour] for hour in range(24)},
                "daily_activity": {date_value.isoformat(): count for date_value, count in sorted(analysis_results.daily_activity_counts.items())},
            },
            json_handle,
            indent=2,
        )
    written_export_paths.append(summary_json_export_path)

    return written_export_paths


# ------------------------------------------------------------
# About/version helpers
# ------------------------------------------------------------

def get_runtime_dependency_status() -> dict[str, str]:
    """Return a short runtime status map for the About dialog."""
    status_map: dict[str, str] = {}
    status_map["ui"] = "CustomTkinter" if USING_CUSTOMTKINTER else "tkinter fallback"
    status_map["matplotlib"] = "available" if MATPLOTLIB_AVAILABLE else "not installed"
    status_map["python"] = (
        f"{os.sys.version_info.major}."
        f"{os.sys.version_info.minor}."
        f"{os.sys.version_info.micro}"
    )
    return status_map


def build_about_dialog_text() -> str:
    """Build About dialog text."""
    runtime_status = get_runtime_dependency_status()

    return "\n".join(
        [
            f"{APP_NAME} {APP_VERSION}",
            APP_SUBTITLE,
            "",
            "Runtime:",
            f"  UI: {runtime_status['ui']}",
            f"  Matplotlib: {runtime_status['matplotlib']}",
            f"  Python: {runtime_status['python']}",
            "",
            "Capabilities:",
            "  - Sort recordings into YYYY/MM/DD folders",
            "  - Index and analyze metadata from WAV files",
            "  - Explore talkgroups, radios and their recordings",
            "  - Export CSV and JSON reports",
            "  - Background job threading with cancel support",
            "  - Chart dashboard and day-of-year activity heatmap",
        ]
    )


# ------------------------------------------------------------
# Application settings and diagnostics helpers
# ------------------------------------------------------------

def get_program_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def get_user_data_directory() -> Path:
    """Return this user's application data folder for SDSorter."""
    if sys.platform == "win32":
        base_directory = os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local"
    elif sys.platform == "darwin":
        base_directory = Path.home() / "Library" / "Application Support"
    else:
        base_directory = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(base_directory) / APP_NAME


def is_portable_build() -> bool:
    """
    Tell the portable build from an installed copy.

    Both use the same executable. The installer leaves its uninstaller beside
    it, and an installed copy usually cannot write to its own folder.
    """
    if not getattr(sys, "frozen", False):
        return False
    program_directory = get_program_directory()
    if any(program_directory.glob("unins*.exe")):
        return False
    try:
        with tempfile.TemporaryFile(dir=str(program_directory)):
            return True
    except OSError:
        return False


@functools.lru_cache(maxsize=None)
def get_application_storage_directory() -> Path:
    """Return the folder for the index, settings and logs, creating it if needed."""
    override_directory = os.environ.get(DATA_DIRECTORY_ENVIRONMENT_VARIABLE)
    if override_directory:
        storage_directory = Path(override_directory)
    elif is_portable_build():
        storage_directory = get_program_directory()
    else:
        storage_directory = get_user_data_directory()
    storage_directory.mkdir(parents=True, exist_ok=True)
    return storage_directory


def get_application_index_file_path() -> Path:
    return get_application_storage_directory() / sdsorter_index.INDEX_FILENAME


def get_application_settings_file_path() -> Path:
    return get_application_storage_directory() / APPLICATION_SETTINGS_FILENAME


def get_application_error_log_file_path() -> Path:
    return get_application_storage_directory() / APPLICATION_ERROR_LOG_FILENAME


def load_application_settings() -> dict:
    """Load settings, importing the file older versions kept beside the program."""
    for settings_file_path in (
        get_application_settings_file_path(),
        get_program_directory() / APPLICATION_SETTINGS_FILENAME,
    ):
        try:
            with open(settings_file_path, "r", encoding="utf-8") as settings_file_handle:
                loaded_settings = json.load(settings_file_handle)
        except (OSError, ValueError):
            continue
        if isinstance(loaded_settings, dict):
            return loaded_settings
    return {}


def save_application_settings(settings_values: dict) -> None:
    settings_file_path = get_application_settings_file_path()
    with open(settings_file_path, "w", encoding="utf-8") as settings_file_handle:
        json.dump(settings_values, settings_file_handle, indent=2)


def append_exception_to_error_log(operation_name: str, exception_text: str, traceback_text: str) -> None:
    error_log_file_path = get_application_error_log_file_path()
    timestamp_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with open(error_log_file_path, "a", encoding="utf-8") as error_log_handle:
        error_log_handle.write(f"[{timestamp_text}] {operation_name}\n")
        error_log_handle.write(f"Error: {exception_text}\n")
        error_log_handle.write(traceback_text.rstrip() + "\n")
        error_log_handle.write("-" * 80 + "\n")


def format_progress_status_text(
    current_count: int,
    total_count: int,
    operation_started_at: Optional[float],
) -> str:
    elapsed_seconds = 0.0
    if operation_started_at is not None:
        elapsed_seconds = max(0.0, time.perf_counter() - operation_started_at)

    files_per_second = (current_count / elapsed_seconds) if elapsed_seconds > 0 else 0.0
    return f"{current_count}/{total_count} · {files_per_second:.1f} f/s · {elapsed_seconds:.1f}s"


# ------------------------------------------------------------
# Queue-based GUI helpers
# ------------------------------------------------------------

class JobMessageQueueLogger:
    """Push log lines into the GUI message queue."""

    def __init__(self, message_queue: queue.Queue, target_name: str):
        self.message_queue = message_queue
        self.target_name = target_name

    def __call__(self, log_message: str) -> None:
        self.message_queue.put(("log", self.target_name, log_message))


class JobMessageQueueProgressReporter:
    """Push progress updates into the GUI message queue."""

    def __init__(self, message_queue: queue.Queue, target_name: str):
        self.message_queue = message_queue
        self.target_name = target_name

    def __call__(
        self,
        current_count: int,
        total_count: int,
        current_item_name: str,
    ) -> None:
        self.message_queue.put(
            ("progress", self.target_name, current_count, total_count, current_item_name)
        )


class JobMessageQueueScanReporter:
    """Push counting/scan-phase updates into the GUI message queue."""

    def __init__(self, message_queue: queue.Queue, target_name: str):
        self.message_queue = message_queue
        self.target_name = target_name

    def __call__(self, files_found: int) -> None:
        self.message_queue.put(("scan_progress", self.target_name, files_found))


# ------------------------------------------------------------
# GUI widget aliases
# ------------------------------------------------------------

if USING_CUSTOMTKINTER:
    BaseWindow = ctk.CTk
    AppFrame = ctk.CTkFrame
    AppButton = ctk.CTkButton
    AppEntry = ctk.CTkEntry
    AppLabel = ctk.CTkLabel
    AppCheckBox = ctk.CTkCheckBox
    AppTabView = ctk.CTkTabview
    AppTextBox = ctk.CTkTextbox
    AppOptionMenu = ctk.CTkOptionMenu
    AppProgressBar = ctk.CTkProgressBar
else:
    BaseWindow = ctk.Tk
    AppFrame = ctk.Frame
    AppButton = ctk.Button
    AppEntry = ctk.Entry
    AppLabel = ctk.Label
    AppCheckBox = ctk.Checkbutton
    AppTabView = None
    AppTextBox = ctk.Text
    AppOptionMenu = None
    AppProgressBar = ttk.Progressbar


# ------------------------------------------------------------
# Main GUI application
# ------------------------------------------------------------

class SDSorterApplication(BaseWindow):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} {APP_VERSION}")
        self.geometry("1280x800")

        self.gui_message_queue: queue.Queue = queue.Queue()

        self.active_sort_thread: Optional[threading.Thread] = None
        self.active_analysis_thread: Optional[threading.Thread] = None

        self.sort_cancel_event = threading.Event()
        self.analysis_cancel_event = threading.Event()

        self.sort_job_is_running = False
        self.analysis_job_is_running = False

        self.latest_analysis_results: Optional[AnalysisOperationResults] = None

        self.sort_job_started_at: Optional[float] = None
        self.analysis_job_started_at: Optional[float] = None

        self.loaded_application_settings = load_application_settings()

        if USING_CUSTOMTKINTER:
            ctk.set_appearance_mode("dark")
            ctk.set_default_color_theme("blue")

        self._build_application_gui()
        self._apply_loaded_settings_to_widgets()
        self.protocol("WM_DELETE_WINDOW", self._handle_application_close)
        self.after(100, self._poll_gui_message_queue)

    # -------------------------
    # GUI construction
    # -------------------------

    def _build_application_gui(self) -> None:
        if USING_CUSTOMTKINTER:
            self.grid_columnconfigure(0, weight=1)
            self.grid_rowconfigure(0, weight=1)
            self.grid_rowconfigure(1, weight=0)

            self.main_tab_view = AppTabView(self)
            self.main_tab_view.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)

            self.sort_tab = self.main_tab_view.add("Sort")
            self.analysis_tab = self.main_tab_view.add("Analyze")
            self.explorer_tab = self.main_tab_view.add("Explore")

            self.footer_about_button = AppButton(
                self,
                text=f"{APP_NAME} {APP_VERSION}",
                command=self.show_about_dialog,
                fg_color="transparent",
                hover_color=("gray20", "gray80"),
                text_color=("gray75", "gray35"),
                border_width=0,
                width=140,
            )
            self.footer_about_button.grid(row=1, column=0, sticky="e", padx=12, pady=(0, 8))
        else:
            self.main_tab_view = ttk.Notebook(self)
            self.main_tab_view.pack(fill="both", expand=True, padx=12, pady=12)

            self.sort_tab = AppFrame(self.main_tab_view)
            self.analysis_tab = AppFrame(self.main_tab_view)
            self.explorer_tab = AppFrame(self.main_tab_view)

            self.main_tab_view.add(self.sort_tab, text="Sort")
            self.main_tab_view.add(self.analysis_tab, text="Analyze")
            self.main_tab_view.add(self.explorer_tab, text="Explore")

            self.footer_about_button = AppButton(
                self,
                text=f"{APP_NAME} {APP_VERSION}",
                command=self.show_about_dialog,
            )
            self.footer_about_button.pack(anchor="e", padx=12, pady=(0, 8))

        self._build_sort_tab()
        self._build_analysis_tab()

        self.explorer_panel = sdsorter_explorer.ExplorerPanel(
            self.explorer_tab,
            get_application_index_file_path(),
            use_dark_mode=USING_CUSTOMTKINTER,
            is_index_busy=lambda: self.analysis_job_is_running,
        )
        self.explorer_panel.pack(fill="both", expand=True)

    def _build_sort_tab(self) -> None:
        parent_frame = self.sort_tab

        try:
            parent_frame.grid_columnconfigure(0, weight=0, minsize=220)
            parent_frame.grid_columnconfigure(1, weight=1, minsize=420)
            parent_frame.grid_columnconfigure(2, weight=0, minsize=190)
        except Exception:
            pass

        AppLabel(parent_frame, text="Source Folder").grid(
            row=0, column=0, sticky="w", padx=10, pady=8
        )
        self.sort_source_directory_entry = AppEntry(parent_frame)
        self.sort_source_directory_entry.grid(
            row=0, column=1, sticky="ew", padx=10, pady=8
        )
        AppButton(
            parent_frame,
            text="Browse",
            command=lambda: self._browse_for_directory(self.sort_source_directory_entry),
        ).grid(row=0, column=2, padx=10, pady=8)

        AppLabel(parent_frame, text="Destination Folder").grid(
            row=1, column=0, sticky="w", padx=10, pady=8
        )
        self.sort_destination_directory_entry = AppEntry(parent_frame)
        self.sort_destination_directory_entry.grid(
            row=1, column=1, sticky="ew", padx=10, pady=8
        )
        AppButton(
            parent_frame,
            text="Browse",
            command=lambda: self._browse_for_directory(
                self.sort_destination_directory_entry
            ),
        ).grid(row=1, column=2, padx=10, pady=8)

        self.sort_move_mode_variable = self._create_boolean_variable(False)
        self.sort_dry_run_variable = self._create_boolean_variable(False)
        self.sort_readonly_variable = self._create_boolean_variable(False)
        self.sort_skip_errors_variable = self._create_boolean_variable(True)

        self._create_checkbox_widget(
            parent_frame,
            "Move instead of copy",
            self.sort_move_mode_variable,
        ).grid(row=2, column=0, sticky="w", padx=10, pady=4)

        self._create_checkbox_widget(
            parent_frame,
            "Dry run",
            self.sort_dry_run_variable,
        ).grid(row=2, column=1, sticky="w", padx=10, pady=4)

        self._create_checkbox_widget(
            parent_frame,
            "Mark destination read-only",
            self.sort_readonly_variable,
        ).grid(row=3, column=0, sticky="w", padx=10, pady=4)

        self._create_checkbox_widget(
            parent_frame,
            "Skip errors and continue",
            self.sort_skip_errors_variable,
        ).grid(row=3, column=1, sticky="w", padx=10, pady=4)

        AppLabel(parent_frame, text="Date Source").grid(
            row=4, column=0, sticky="w", padx=10, pady=8
        )
        self.sort_date_source_widget = self._create_option_widget(
            parent_frame,
            ["filename", "mtime"],
            "filename",
        )
        self.sort_date_source_widget.grid(
            row=4, column=1, sticky="w", padx=10, pady=8
        )

        self.sort_action_button_frame = AppFrame(
            parent_frame,
            fg_color="transparent" if USING_CUSTOMTKINTER else None,
        )
        self.sort_action_button_frame.grid(
            row=5, column=0, sticky="w", padx=10, pady=12
        )

        self.sort_start_button = AppButton(
            self.sort_action_button_frame,
            text="Start Sorting",
            command=self.start_sort_job,
        )
        self.sort_start_button.grid(row=0, column=0, padx=(0, 10), pady=0, sticky="w")

        self.sort_cancel_button = AppButton(
            self.sort_action_button_frame,
            text="Cancel",
            command=self.cancel_sort_job,
        )
        self.sort_cancel_button.grid(row=0, column=1, padx=(0, 10), pady=0, sticky="w")
        self.sort_cancel_button.configure(state="disabled")

        self.sort_save_log_button = AppButton(
            self.sort_action_button_frame,
            text="Save Log",
            command=self.save_sort_log_to_file,
        )
        self.sort_save_log_button.grid(row=0, column=2, padx=(0, 10), pady=0, sticky="w")

        self.sort_progress_bar = self._create_progress_widget(parent_frame)
        self.sort_progress_bar.grid(row=5, column=1, sticky="ew", padx=10, pady=12)
        self._set_progress_widget_fraction(self.sort_progress_bar, 0)

        self.sort_progress_percent_label = AppLabel(
            parent_frame,
            text="0.0%",
            width=70,
            anchor="w",
        )
        self.sort_progress_percent_label.grid(row=5, column=2, padx=10, pady=12, sticky="w")

        self.sort_current_item_label = AppLabel(
            parent_frame,
            text="Idle",
            anchor="w",
            justify="left",
        )
        self.sort_current_item_label.grid(
            row=6, column=1, columnspan=2, padx=10, pady=(0, 4), sticky="w"
        )

        AppLabel(parent_frame, text="Sort Log").grid(
            row=7, column=0, sticky="w", padx=10, pady=(8, 0)
        )
        self.sort_log_text_widget = self._create_text_widget(parent_frame, height=350)
        self.sort_log_text_widget.grid(
            row=8, column=0, columnspan=3, sticky="nsew", padx=10, pady=8
        )

        try:
            parent_frame.grid_rowconfigure(8, weight=1)
        except Exception:
            pass

    def _build_analysis_tab(self) -> None:
        parent_frame = self.analysis_tab

        try:
            parent_frame.grid_columnconfigure(0, weight=0, minsize=220)
            parent_frame.grid_columnconfigure(1, weight=1, minsize=420)
            parent_frame.grid_columnconfigure(2, weight=0, minsize=190)
        except Exception:
            pass

        AppLabel(parent_frame, text="Audio Folder").grid(
            row=0, column=0, sticky="w", padx=10, pady=8
        )
        self.analysis_root_directory_entry = AppEntry(parent_frame)
        self.analysis_root_directory_entry.grid(
            row=0, column=1, sticky="ew", padx=10, pady=8
        )
        AppButton(
            parent_frame,
            text="Browse",
            command=lambda: self._browse_for_directory(
                self.analysis_root_directory_entry
            ),
        ).grid(row=0, column=2, padx=10, pady=8)

        self.analysis_action_button_frame = AppFrame(
            parent_frame,
            fg_color="transparent" if USING_CUSTOMTKINTER else None,
        )
        self.analysis_action_button_frame.grid(
            row=1, column=0, sticky="w", padx=10, pady=12
        )

        self.analysis_start_button = AppButton(
            self.analysis_action_button_frame,
            text="Analyze",
            command=self.start_analysis_job,
        )
        self.analysis_start_button.grid(row=0, column=0, padx=(0, 10), pady=0, sticky="w")

        self.analysis_cancel_button = AppButton(
            self.analysis_action_button_frame,
            text="Cancel",
            command=self.cancel_analysis_job,
        )
        self.analysis_cancel_button.grid(row=0, column=1, padx=(0, 10), pady=0, sticky="w")
        self.analysis_cancel_button.configure(state="disabled")

        self.analysis_export_button = AppButton(
            self.analysis_action_button_frame,
            text="Export CSV",
            command=self.export_latest_analysis,
        )
        self.analysis_export_button.grid(row=0, column=2, padx=(0, 10), pady=0, sticky="w")
        self.analysis_export_button.configure(state="disabled")

        self.analysis_show_charts_button = AppButton(
            self.analysis_action_button_frame,
            text="Show Charts",
            command=self.show_analysis_charts,
        )
        self.analysis_show_charts_button.grid(row=0, column=3, padx=(0, 10), pady=0, sticky="w")
        self.analysis_show_charts_button.configure(state="disabled")

        self.analysis_progress_bar = self._create_progress_widget(parent_frame)
        self.analysis_progress_bar.grid(
            row=1, column=1, sticky="ew", padx=10, pady=12
        )
        self._set_progress_widget_fraction(self.analysis_progress_bar, 0)

        self.analysis_progress_percent_label = AppLabel(
            parent_frame,
            text="0.0%",
            width=70,
            anchor="w",
        )
        self.analysis_progress_percent_label.grid(
            row=1, column=2, padx=10, pady=12, sticky="w"
        )

        self.analysis_current_item_label = AppLabel(
            parent_frame,
            text="Idle",
            anchor="w",
            justify="left",
        )
        self.analysis_current_item_label.grid(
            row=2, column=1, columnspan=2, padx=10, pady=(0, 4), sticky="w"
        )

        AppLabel(parent_frame, text="Analysis Results").grid(
            row=3, column=0, sticky="w", padx=10, pady=(8, 0)
        )
        self.analysis_results_text_widget = self._create_text_widget(
            parent_frame,
            height=440,
        )
        self.analysis_results_text_widget.grid(
            row=4, column=0, columnspan=3, sticky="nsew", padx=10, pady=8
        )

        try:
            parent_frame.grid_rowconfigure(4, weight=1)
        except Exception:
            pass

    # -------------------------
    # Generic widget helpers
    # -------------------------

    def _create_boolean_variable(self, initial_value: bool):
        return ctk.BooleanVar(value=initial_value)

    def _create_checkbox_widget(self, parent_frame, text: str, variable):
        if USING_CUSTOMTKINTER:
            return AppCheckBox(parent_frame, text=text, variable=variable)
        return AppCheckBox(
            parent_frame,
            text=text,
            variable=variable,
            onvalue=True,
            offvalue=False,
        )

    def _create_option_widget(
        self,
        parent_frame,
        option_values: list[str],
        default_value: str,
    ):
        if USING_CUSTOMTKINTER:
            option_widget = AppOptionMenu(parent_frame, values=option_values)
            option_widget.set(default_value)
            return option_widget

        string_variable = ctk.StringVar(value=default_value)
        option_widget = ttk.Combobox(
            parent_frame,
            values=option_values,
            textvariable=string_variable,
            state="readonly",
        )
        option_widget.set(default_value)
        return option_widget

    def _get_option_widget_value(self, option_widget) -> str:
        try:
            return option_widget.get()
        except Exception:
            return "filename"

    def _create_progress_widget(self, parent_frame):
        if USING_CUSTOMTKINTER:
            return AppProgressBar(parent_frame)
        return AppProgressBar(parent_frame, orient="horizontal", mode="determinate")

    def _set_progress_widget_fraction(
        self,
        progress_widget,
        fraction_complete: float,
    ) -> None:
        bounded_fraction = max(0.0, min(1.0, fraction_complete))
        if USING_CUSTOMTKINTER:
            progress_widget.set(bounded_fraction)
        else:
            progress_widget["value"] = bounded_fraction * 100

    def _create_text_widget(self, parent_frame, height: int = 200):
        return AppTextBox(parent_frame, height=height)

    def _append_line_to_text_widget(self, text_widget, text_line: str) -> None:
        text_widget.insert("end", text_line + "\n")
        try:
            text_widget.see("end")
        except Exception:
            pass

    def _clear_text_widget(self, text_widget) -> None:
        text_widget.delete("1.0", "end")

    def _browse_for_directory(self, target_entry_widget) -> None:
        selected_directory = filedialog.askdirectory()
        if selected_directory:
            target_entry_widget.delete(0, "end")
            target_entry_widget.insert(0, selected_directory)
            self._persist_current_widget_settings()

    def show_about_dialog(self) -> None:
        messagebox.showinfo(
            f"{APP_NAME} {APP_VERSION}",
            build_about_dialog_text(),
        )

    def save_sort_log_to_file(self) -> None:
        save_path = filedialog.asksaveasfilename(
            title="Save Sort Log",
            defaultextension=".txt",
            filetypes=[("Text Files", "*.txt"), ("All Files", "*.*")],
        )
        if not save_path:
            return

        try:
            log_contents = self.sort_log_text_widget.get("1.0", "end")
            with open(save_path, "w", encoding="utf-8") as log_output_handle:
                log_output_handle.write(log_contents)
        except Exception as save_exception:
            messagebox.showerror("Save failed", str(save_exception))


    # -------------------------
    # Chart helpers
    # -------------------------

    def _truncate_chart_label(self, label_text: str, maximum_length: int = 28) -> str:
        if len(label_text) <= maximum_length:
            return label_text
        return label_text[: maximum_length - 3] + "..."

    def _style_matplotlib_axis(self, axis) -> None:
        axis.set_facecolor("#2b2b2b")
        axis.tick_params(colors="white")
        axis.xaxis.label.set_color("white")
        axis.yaxis.label.set_color("white")
        axis.title.set_color("white")
        for spine in axis.spines.values():
            spine.set_color("white")

    def _plot_counter_barh(
        self,
        axis,
        chart_title: str,
        counter_values: Counter,
        top_n: int = 10,
    ) -> None:
        most_common_values = counter_values.most_common(top_n)
        if not most_common_values:
            axis.text(0.5, 0.5, "No data", color="white", ha="center", va="center")
            axis.set_title(chart_title)
            self._style_matplotlib_axis(axis)
            return

        chart_labels = [
            self._truncate_chart_label(item_name)
            for item_name, _ in reversed(most_common_values)
        ]
        chart_counts = [item_count for _, item_count in reversed(most_common_values)]

        axis.barh(chart_labels, chart_counts)
        axis.set_title(chart_title)
        axis.set_xlabel("Count")
        self._style_matplotlib_axis(axis)

    def _plot_hourly_activity_chart(
        self,
        axis,
        analysis_results: AnalysisOperationResults,
    ) -> None:
        hour_labels = [f"{hour_value:02d}:00" for hour_value in range(24)]
        hourly_counts = [
            analysis_results.hourly_activity_counts[hour_value] for hour_value in range(24)
        ]
        axis.bar(range(24), hourly_counts)
        axis.set_title("Hourly Activity")
        axis.set_xlabel("Hour")
        axis.set_ylabel("Count")
        axis.set_xticks(range(24))
        axis.set_xticklabels(hour_labels, rotation=45, ha="right")
        self._style_matplotlib_axis(axis)

    def _plot_daily_activity_heatmap(
        self,
        axis,
        analysis_results: AnalysisOperationResults,
        selected_year: Optional[int] = None,
    ):
        """Draw the heatmap on a cleared axis and return its image."""
        heatmap_matrix = build_daily_activity_heatmap_matrix(
            analysis_results.daily_activity_counts, selected_year
        )
        axis.clear()
        heatmap_image = axis.imshow(heatmap_matrix, aspect="auto", interpolation="nearest")
        axis.set_title(f"Daily Activity Heatmap ({selected_year or ALL_YEARS_LABEL})")
        axis.set_xlabel("Day of Month")
        axis.set_ylabel("Month")
        axis.set_xticks(range(31))
        axis.set_xticklabels([str(day_value) for day_value in range(1, 32)], rotation=45, ha="right")
        axis.set_yticks(range(12))
        axis.set_yticklabels(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"])
        self._style_matplotlib_axis(axis)
        return heatmap_image

    def show_analysis_charts(self) -> None:
        if self.latest_analysis_results is None:
            messagebox.showinfo("No results", "Run an analysis first.")
            return

        if not MATPLOTLIB_AVAILABLE or Figure is None or FigureCanvasTkAgg is None:
            messagebox.showerror(
                "Charts unavailable",
                "Matplotlib is not installed. Install it with:\n\npy -m pip install matplotlib",
            )
            return

        chart_window = ctk.CTkToplevel(self) if USING_CUSTOMTKINTER else ctk.Toplevel(self)
        chart_window.title(f"{APP_NAME} Charts")
        chart_window.geometry("1400x980")

        if USING_CUSTOMTKINTER:
            chart_window.grid_columnconfigure(0, weight=1)
            chart_window.grid_rowconfigure(1, weight=1)

        chart_toolbar_frame = AppFrame(
            chart_window,
            fg_color="transparent" if USING_CUSTOMTKINTER else None,
        )
        if USING_CUSTOMTKINTER:
            chart_toolbar_frame.grid(row=0, column=0, sticky="ew", padx=10, pady=10)
        else:
            chart_toolbar_frame.pack(fill="x", padx=10, pady=10)

        dashboard_figure = Figure(figsize=(16, 12), dpi=100)
        dashboard_figure.patch.set_facecolor("#2b2b2b")
        chart_axes = dashboard_figure.subplots(4, 2)

        self._plot_counter_barh(
            chart_axes[0][0],
            "Top Channels",
            self.latest_analysis_results.channel_name_counts,
            top_n=10,
        )
        self._plot_counter_barh(
            chart_axes[0][1],
            "Top Regions",
            self.latest_analysis_results.region_name_counts,
            top_n=10,
        )
        self._plot_counter_barh(
            chart_axes[1][0],
            "Top Systems",
            self.latest_analysis_results.system_name_counts,
            top_n=10,
        )
        self._plot_counter_barh(
            chart_axes[1][1],
            "Top Talkgroups",
            self.latest_analysis_results.talkgroup_counts,
            top_n=10,
        )
        self._plot_counter_barh(
            chart_axes[2][0],
            "Top Source / NAC Values",
            self.latest_analysis_results.source_field_counts,
            top_n=10,
        )
        self._plot_counter_barh(
            chart_axes[2][1],
            "Top Unit Identifiers",
            self.latest_analysis_results.unit_identifier_counts,
            top_n=10,
        )
        self._plot_hourly_activity_chart(
            chart_axes[3][0],
            self.latest_analysis_results,
        )
        # Keep these results even if a new analysis starts while the window is open.
        charted_results = self.latest_analysis_results
        heatmap_axis = chart_axes[3][1]
        heatmap_colorbar = dashboard_figure.colorbar(
            self._plot_daily_activity_heatmap(heatmap_axis, charted_results),
            ax=heatmap_axis,
            fraction=0.046,
            pad=0.04,
        )

        dashboard_figure.tight_layout()

        def change_heatmap_year(selected_label: str) -> None:
            selected_year = (
                None if selected_label == ALL_YEARS_LABEL else int(selected_label)
            )
            heatmap_colorbar.update_normal(
                self._plot_daily_activity_heatmap(
                    heatmap_axis, charted_results, selected_year
                )
            )
            chart_canvas.draw_idle()

        def save_chart_dashboard_to_png() -> None:
            save_path = filedialog.asksaveasfilename(
                title="Save Chart Dashboard",
                defaultextension=".png",
                filetypes=[("PNG Files", "*.png"), ("All Files", "*.*")],
            )
            if not save_path:
                return
            try:
                dashboard_figure.savefig(save_path, facecolor=dashboard_figure.get_facecolor(), bbox_inches="tight")
                messagebox.showinfo("Saved", f"Chart dashboard saved to:\n{save_path}")
            except Exception as chart_save_exception:
                append_exception_to_error_log(
                    "save_chart_dashboard_to_png",
                    str(chart_save_exception),
                    traceback.format_exc(),
                )
                messagebox.showerror("Save failed", str(chart_save_exception))

        chart_save_button = AppButton(
            chart_toolbar_frame,
            text="Save PNG",
            command=save_chart_dashboard_to_png,
        )
        if USING_CUSTOMTKINTER:
            chart_save_button.grid(row=0, column=0, padx=(0, 10), pady=0, sticky="w")
        else:
            chart_save_button.pack(side="left", padx=(0, 10))

        chart_close_button = AppButton(
            chart_toolbar_frame,
            text="Close",
            command=chart_window.destroy,
        )
        if USING_CUSTOMTKINTER:
            chart_close_button.grid(row=0, column=1, padx=(0, 10), pady=0, sticky="w")
        else:
            chart_close_button.pack(side="left", padx=(0, 10))

        heatmap_year_label = AppLabel(chart_toolbar_frame, text="Heatmap year")
        heatmap_year_widget = self._create_option_widget(
            chart_toolbar_frame,
            [ALL_YEARS_LABEL]
            + [
                str(year)
                for year in sorted(
                    {day.year for day in charted_results.daily_activity_counts}
                )
            ],
            ALL_YEARS_LABEL,
        )
        if USING_CUSTOMTKINTER:
            heatmap_year_widget.configure(command=change_heatmap_year)
            heatmap_year_label.grid(row=0, column=2, padx=(10, 6), sticky="w")
            heatmap_year_widget.grid(row=0, column=3, sticky="w")
        else:
            heatmap_year_widget.bind(
                "<<ComboboxSelected>>",
                lambda _event: change_heatmap_year(heatmap_year_widget.get()),
            )
            heatmap_year_label.pack(side="left", padx=(10, 6))
            heatmap_year_widget.pack(side="left")

        chart_canvas = FigureCanvasTkAgg(dashboard_figure, master=chart_window)
        chart_canvas.draw()

        chart_widget = chart_canvas.get_tk_widget()
        if USING_CUSTOMTKINTER:
            chart_widget.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        else:
            chart_widget.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    # -------------------------
    # Settings helpers
    # -------------------------

    def _persist_current_widget_settings(self) -> None:
        current_settings = {
            "sort_source_directory": self.sort_source_directory_entry.get().strip(),
            "sort_destination_directory": self.sort_destination_directory_entry.get().strip(),
            "analysis_root_directory": self.analysis_root_directory_entry.get().strip(),
            "sort_move_mode": bool(self.sort_move_mode_variable.get()),
            "sort_dry_run_mode": bool(self.sort_dry_run_variable.get()),
            "sort_readonly_mode": bool(self.sort_readonly_variable.get()),
            "sort_skip_errors_mode": bool(self.sort_skip_errors_variable.get()),
            "sort_date_source_mode": self._get_option_widget_value(self.sort_date_source_widget),
        }

        try:
            save_application_settings(current_settings)
        except Exception:
            pass

    def _apply_loaded_settings_to_widgets(self) -> None:
        loaded_settings = self.loaded_application_settings or {}

        if loaded_settings.get("sort_source_directory"):
            self.sort_source_directory_entry.insert(0, loaded_settings["sort_source_directory"])

        if loaded_settings.get("sort_destination_directory"):
            self.sort_destination_directory_entry.insert(0, loaded_settings["sort_destination_directory"])

        if loaded_settings.get("analysis_root_directory"):
            self.analysis_root_directory_entry.insert(0, loaded_settings["analysis_root_directory"])

        self.sort_move_mode_variable.set(bool(loaded_settings.get("sort_move_mode", False)))
        self.sort_dry_run_variable.set(bool(loaded_settings.get("sort_dry_run_mode", False)))
        self.sort_readonly_variable.set(bool(loaded_settings.get("sort_readonly_mode", False)))
        self.sort_skip_errors_variable.set(bool(loaded_settings.get("sort_skip_errors_mode", True)))

        saved_date_source_mode = loaded_settings.get("sort_date_source_mode", "filename")
        try:
            self.sort_date_source_widget.set(saved_date_source_mode)
        except Exception:
            pass

    def _handle_application_close(self) -> None:
        self._persist_current_widget_settings()
        self.explorer_panel.close()
        self.destroy()

    # -------------------------
    # Sort job controls
    # -------------------------

    def start_sort_job(self) -> None:
        if self.sort_job_is_running:
            messagebox.showinfo("Sorter busy", "A sort job is already running.")
            return

        source_directory_text = self.sort_source_directory_entry.get().strip().strip('"')
        destination_directory_text = (
            self.sort_destination_directory_entry.get().strip().strip('"')
        )
        # Path("") is the current folder, so empty fields are checked as text.
        source_directory_path = Path(source_directory_text)
        destination_directory_path = Path(destination_directory_text)

        if not source_directory_text or not source_directory_path.is_dir():
            messagebox.showerror(
                "Invalid source",
                "Please select a valid source folder.",
            )
            return

        if not destination_directory_text:
            messagebox.showerror(
                "Invalid destination",
                "Please select a destination folder.",
            )
            return

        self._persist_current_widget_settings()

        sort_options = SortOperationOptions(
            source_directory_path=source_directory_path,
            destination_directory_path=destination_directory_path,
            move_files_instead_of_copying=bool(self.sort_move_mode_variable.get()),
            perform_dry_run_only=bool(self.sort_dry_run_variable.get()),
            mark_destination_files_readonly=bool(self.sort_readonly_variable.get()),
            skip_individual_file_errors=bool(self.sort_skip_errors_variable.get()),
            date_source_mode=self._get_option_widget_value(self.sort_date_source_widget),
        )

        self._clear_text_widget(self.sort_log_text_widget)
        self._set_progress_widget_fraction(self.sort_progress_bar, 0)
        self.sort_progress_percent_label.configure(text="0.0%")
        self.sort_current_item_label.configure(text="Scanning database, please wait...")
        self.sort_start_button.configure(state="disabled")
        self.sort_cancel_button.configure(state="normal")
        self.sort_cancel_event.clear()
        self.sort_job_is_running = True
        self.sort_job_started_at = time.perf_counter()

        queue_logger = JobMessageQueueLogger(self.gui_message_queue, "sort")
        queue_progress_reporter = JobMessageQueueProgressReporter(
            self.gui_message_queue,
            "sort",
        )
        queue_scan_reporter = JobMessageQueueScanReporter(
            self.gui_message_queue,
            "sort",
        )

        def sort_worker() -> None:
            try:
                sort_results = run_sort_operation(
                    sort_options,
                    progress_callback=queue_progress_reporter,
                    log_callback=queue_logger,
                    cancel_event=self.sort_cancel_event,
                    scan_progress_callback=queue_scan_reporter,
                )
                self.gui_message_queue.put(("sort_done", sort_results))
            except Exception as sort_exception:
                self.gui_message_queue.put(
                    ("sort_error", str(sort_exception), traceback.format_exc())
                )

        self.active_sort_thread = threading.Thread(target=sort_worker, daemon=True)
        self.active_sort_thread.start()

    def cancel_sort_job(self) -> None:
        if self.sort_job_is_running:
            self.sort_cancel_event.set()
            self.sort_current_item_label.configure(text="Cancelling...")
            self.sort_cancel_button.configure(state="disabled")

    # -------------------------
    # Analysis job controls
    # -------------------------

    def start_analysis_job(self) -> None:
        if self.analysis_job_is_running:
            messagebox.showinfo("Analyzer busy", "An analysis job is already running.")
            return
        if self.explorer_panel.is_applying_names:
            messagebox.showinfo("Index busy", "Name rules are being applied. Try again soon.")
            return

        analysis_root_directory = self.analysis_root_directory_entry.get().strip().strip('"')
        if not analysis_root_directory or not Path(analysis_root_directory).is_dir():
            messagebox.showerror(
                "Invalid folder",
                "Please select a valid audio folder.",
            )
            return

        self._persist_current_widget_settings()

        self._clear_text_widget(self.analysis_results_text_widget)
        self._set_progress_widget_fraction(self.analysis_progress_bar, 0)
        self.analysis_progress_percent_label.configure(text="0.0%")
        self.analysis_current_item_label.configure(text="Running...")
        self.analysis_start_button.configure(state="disabled")
        self.analysis_cancel_button.configure(state="normal")
        self.analysis_export_button.configure(state="disabled")
        self.analysis_show_charts_button.configure(state="disabled")
        self.analysis_cancel_event.clear()
        self.analysis_job_is_running = True
        self.analysis_job_started_at = time.perf_counter()
        self.latest_analysis_results = None

        queue_logger = JobMessageQueueLogger(self.gui_message_queue, "analysis")
        queue_progress_reporter = JobMessageQueueProgressReporter(
            self.gui_message_queue,
            "analysis",
        )
        queue_scan_reporter = JobMessageQueueScanReporter(
            self.gui_message_queue,
            "analysis",
        )

        def analysis_worker() -> None:
            try:
                analysis_results = run_analysis_operation(
                    analysis_root_directory,
                    progress_callback=queue_progress_reporter,
                    log_callback=queue_logger,
                    cancel_event=self.analysis_cancel_event,
                    scan_progress_callback=queue_scan_reporter,
                )
                self.gui_message_queue.put(("analysis_done", analysis_results))
            except Exception as analysis_exception:
                self.gui_message_queue.put(("analysis_error", str(analysis_exception), traceback.format_exc()))

        self.active_analysis_thread = threading.Thread(
            target=analysis_worker,
            daemon=True,
        )
        self.active_analysis_thread.start()

    def cancel_analysis_job(self) -> None:
        if self.analysis_job_is_running:
            self.analysis_cancel_event.set()
            self.analysis_current_item_label.configure(text="Cancelling...")
            self.analysis_cancel_button.configure(state="disabled")

    def export_latest_analysis(self) -> None:
        if self.latest_analysis_results is None:
            messagebox.showinfo("No results", "Run an analysis first.")
            return

        export_directory = filedialog.askdirectory()
        if not export_directory:
            return

        try:
            written_files = export_analysis_results_to_csv_files(
                self.latest_analysis_results,
                export_directory,
            )
            messagebox.showinfo("Export complete", "\n".join(written_files))
        except Exception as export_exception:
            append_exception_to_error_log(
                "export_latest_analysis",
                str(export_exception),
                traceback.format_exc(),
            )
            messagebox.showerror("Export failed", str(export_exception))

    # -------------------------
    # Analysis rendering
    # -------------------------

    def _render_analysis_results(
        self,
        analysis_results: AnalysisOperationResults,
    ) -> None:
        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Analysis Summary ===",
        )
        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            f"Root: {analysis_results.analyzed_root_directory}",
        )
        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            f"Total WAV files found: {analysis_results.total_wav_files_found}",
        )
        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            f"Successfully parsed: {analysis_results.successfully_parsed_wav_files}",
        )
        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            f"Skipped / failed: {analysis_results.skipped_or_failed_wav_files}",
        )
        for file_path, skip_reason in analysis_results.skipped_files[:20]:
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"  {file_path}: {skip_reason}",
            )
        if len(analysis_results.skipped_files) > 20:
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                "  Export CSV lists every skipped file.",
            )
        for count_label, count_value in (
            ("Unique recordings", analysis_results.unique_recordings),
            ("New since last scan", analysis_results.new_recordings),
            ("Files newly missing", analysis_results.newly_missing_files),
        ):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{count_label}: {count_value}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Top Talkgroups ===",
        )
        for talkgroup_label, count in analysis_results.talkgroup_counts.most_common(25):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{talkgroup_label}: {count}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Top Channels ===",
        )
        for channel_name, channel_count in analysis_results.channel_name_counts.most_common(25):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{channel_name}: {channel_count}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Regions ===",
        )
        for region_name, region_count in analysis_results.region_name_counts.most_common():
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{region_name}: {region_count}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Systems ===",
        )
        for system_name, system_count in analysis_results.system_name_counts.most_common():
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{system_name}: {system_count}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Activity by Hour ===",
        )
        for hour_value in range(24):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{hour_value:02d}:00 - {analysis_results.hourly_activity_counts[hour_value]}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Daily Activity Heatmap ===",
        )
        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "Use 'Show Charts' to view the full day-of-year style heatmap dashboard.",
        )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Top Source / NAC Values ===",
        )
        for source_value, source_count in analysis_results.source_field_counts.most_common(25):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{source_value}: {source_count}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Top Unit Identifiers ===",
        )
        for unit_identifier, unit_count in analysis_results.unit_identifier_counts.most_common(25):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{unit_identifier}: {unit_count}",
            )
        self._append_line_to_text_widget(self.analysis_results_text_widget, "")

        self._append_line_to_text_widget(
            self.analysis_results_text_widget,
            "=== Top Comments / Groups ===",
        )
        for comment_text, comment_count in analysis_results.comment_field_counts.most_common(25):
            self._append_line_to_text_widget(
                self.analysis_results_text_widget,
                f"{comment_text}: {comment_count}",
            )

    # -------------------------
    # Queue polling
    # -------------------------

    def _poll_gui_message_queue(self) -> None:
        try:
            while True:
                queued_message = self.gui_message_queue.get_nowait()
                message_type = queued_message[0]

                if message_type == "log":
                    _, target_name, log_message = queued_message
                    if target_name == "sort":
                        self._append_line_to_text_widget(
                            self.sort_log_text_widget,
                            log_message,
                        )
                    elif target_name == "analysis":
                        self._append_line_to_text_widget(
                            self.analysis_results_text_widget,
                            log_message,
                        )

                elif message_type == "scan_progress":
                    _, target_name, files_found = queued_message

                    if target_name == "sort":
                        self.sort_progress_percent_label.configure(text="0.0%")
                        self.sort_current_item_label.configure(
                            text=f"Scanning database... ({files_found:,} found)"
                        )
                    elif target_name == "analysis":
                        self.analysis_current_item_label.configure(
                            text=f"Counting files... ({files_found:,} found)"
                        )

                elif message_type == "progress":
                    (
                        _,
                        target_name,
                        current_count,
                        total_count,
                        current_item_name,
                    ) = queued_message

                    if target_name == "sort":
                        progress_fraction = (
                            current_count / total_count if total_count else 0
                        )
                        self._set_progress_widget_fraction(
                            self.sort_progress_bar,
                            progress_fraction,
                        )
                        self.sort_progress_percent_label.configure(
                            text=f"{progress_fraction * 100:.1f}%"
                        )
                        self.sort_current_item_label.configure(
                            text=(
                                f"{format_progress_status_text(current_count, total_count, self.sort_job_started_at)}"
                                f" · {current_item_name}"
                            )
                        )
                    elif target_name == "analysis":
                        progress_fraction = (
                            current_count / total_count if total_count else 0
                        )
                        self._set_progress_widget_fraction(
                            self.analysis_progress_bar,
                            progress_fraction,
                        )
                        self.analysis_progress_percent_label.configure(
                            text=f"{progress_fraction * 100:.1f}%"
                        )
                        self.analysis_current_item_label.configure(
                            text=(
                                f"{format_progress_status_text(current_count, total_count, self.analysis_job_started_at)}"
                                f" · {current_item_name}"
                            )
                        )

                elif message_type == "sort_done":
                    _, sort_results = queued_message
                    counts_text = sort_results.describe_counts()

                    self.sort_job_is_running = False
                    self.sort_job_started_at = None
                    self.sort_start_button.configure(state="normal")
                    self.sort_cancel_button.configure(state="disabled")

                    if sort_results.was_cancelled:
                        self.sort_progress_percent_label.configure(text="—")
                        self.sort_current_item_label.configure(
                            text=f"Cancelled · {counts_text}"
                        )
                        self._append_line_to_text_widget(
                            self.sort_log_text_widget,
                            f"Cancelled. {counts_text}",
                        )
                    else:
                        self.sort_progress_percent_label.configure(text="100.0%")
                        self.sort_current_item_label.configure(
                            text=f"Done · {counts_text}"
                        )
                        self._append_line_to_text_widget(
                            self.sort_log_text_widget,
                            f"{'Dry run complete' if sort_results.was_dry_run else 'Completed'}. {counts_text}",
                        )

                elif message_type == "sort_error":
                    _, error_text, traceback_text = queued_message
                    self.sort_job_is_running = False
                    self.sort_job_started_at = None
                    self.sort_start_button.configure(state="normal")
                    self.sort_cancel_button.configure(state="disabled")
                    self.sort_progress_percent_label.configure(text="—")
                    self.sort_current_item_label.configure(text="Failed")
                    append_exception_to_error_log("sort_operation", error_text, traceback_text)
                    messagebox.showerror("Sort failed", error_text)

                elif message_type == "analysis_done":
                    _, analysis_results = queued_message
                    self.analysis_job_is_running = False
                    self.analysis_job_started_at = None
                    self.analysis_start_button.configure(state="normal")
                    self.analysis_cancel_button.configure(state="disabled")
                    self.analysis_show_charts_button.configure(state="disabled")
                    self.analysis_export_button.configure(state="normal")
                    self.analysis_show_charts_button.configure(
                        state="normal" if MATPLOTLIB_AVAILABLE else "disabled"
                    )
                    self.latest_analysis_results = analysis_results

                    self.analysis_progress_percent_label.configure(text="100.0%")
                    self.analysis_current_item_label.configure(
                        text=(
                            "Done · "
                            f"{analysis_results.successfully_parsed_wav_files:,}/"
                            f"{analysis_results.total_wav_files_found:,}"
                        )
                    )

                    self._clear_text_widget(self.analysis_results_text_widget)
                    self._render_analysis_results(analysis_results)
                    self.explorer_panel.refresh()

                elif message_type == "analysis_error":
                    _, error_text, traceback_text = queued_message
                    self.analysis_job_is_running = False
                    self.analysis_job_started_at = None
                    self.analysis_start_button.configure(state="normal")
                    self.analysis_cancel_button.configure(state="disabled")

                    if "cancelled by user" in error_text.lower():
                        self.analysis_progress_percent_label.configure(text="—")
                        self.analysis_current_item_label.configure(text="Cancelled")
                    else:
                        self.analysis_progress_percent_label.configure(text="—")
                        self.analysis_current_item_label.configure(text="Failed")
                        append_exception_to_error_log("analysis_operation", error_text, traceback_text)
                        messagebox.showerror("Analysis failed", error_text)

        except queue.Empty:
            pass

        self.after(100, self._poll_gui_message_queue)


def main() -> None:
    application = SDSorterApplication()
    application.mainloop()


if __name__ == "__main__":
    main()
