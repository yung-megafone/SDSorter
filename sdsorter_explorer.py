"""
Explorer tab: browse talkgroups and radios in the recording index.

Built from tkinter and ttk only, so it works with and without CustomTkinter.
Database work runs on background threads; the GUI thread only draws results.
Recordings are never changed.
"""

from __future__ import annotations

import csv
import os
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import tkinter as tk
from dataclasses import dataclass, replace
from datetime import date, timedelta
from pathlib import Path
from tkinter import filedialog, font as tkfont, messagebox, ttk
from typing import Any, Callable, Optional

import sdsorter_queries as queries
from sdsorter_activity import (
    BURST_BREAK_MINUTES,
    SCANNER_SILENCE_MINUTES,
    describe_bursts,
    describe_usual_hours,
    format_gap,
)
from sdsorter_index import needs_preparation, open_index, open_index_for_reading
from sdsorter_queries import Filters, Subject, SubjectDetails
from sdsorter_transcripts import (
    MINIMUM_SECONDS,
    Clip,
    SpeechFiles,
    SpeechJob,
    Transcript,
    TranscriptionCancelled,
    build_word_list_id,
    clean_word_list,
    has_nvidia_card,
    load_word_list,
    save_word_list,
)

RESULT_POLL_MILLISECONDS = 50
SEARCH_DELAY_MILLISECONDS = 300
TABLE_ROWS_PER_STEP = 500
WEEKDAY_NAMES = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
ANY_CHOICE = "All"

COVERAGE_NOTE = (
    "A day or hour counts as covered if any recording from any system exists "
    "in it. This is an estimate: silence can also mean the scanner was off, out "
    "of range, on another channel or avoiding that system.\n\n"
    f"A burst ends after {BURST_BREAK_MINUTES} minutes without a recording on the "
    "talkgroup. The time between bursts is the median, leaving out gaps with "
    f"{SCANNER_SILENCE_MINUTES} minutes or more without recordings from any system."
)


@dataclass(frozen=True)
class Palette:
    background: str
    field: str
    text: str
    muted: str
    accent: str
    border: str
    error: str


DARK_PALETTE = Palette("#2b2b2b", "#1f1f1f", "#e6e6e6", "#9a9a9a", "#2f8fdd", "#4a4a4a", "#ff7b72")
LIGHT_PALETTE = Palette("#f0f0f0", "#ffffff", "#1a1a1a", "#666666", "#1f6fb5", "#c4c4c4", "#b3261e")


# ------------------------------------------------------------
# Formatting
# ------------------------------------------------------------

def format_duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    if seconds < 60:
        return f"{seconds:.1f} s"
    minutes, whole_seconds = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours:,} h {minutes:02d} min"
    return f"{minutes} min {whole_seconds:02d} s"


def format_transcript(row) -> str:
    if row.transcript is None:
        return ""
    if not row.transcript:
        return "(no speech found)"
    return ("(?) " if row.is_doubtful else "") + row.transcript


def format_average(seconds: float) -> str:
    """Format an average, for which whole minutes are precise enough."""
    return format_duration(seconds) if seconds < 60 else format_gap(seconds)


def format_remaining(seconds: float) -> str:
    return "under a minute left" if seconds < 60 else f"about {format_gap(seconds)} left"


def describe_airtime(seconds: float, days_heard: int) -> str:
    """Describe total airtime and the average over the days with recordings."""
    return (
        f"{format_duration(seconds)} of airtime,"
        f" about {format_average(seconds / days_heard)} per day heard"
    )


def format_radio(subject: Subject, name: str) -> str:
    if subject.is_alias:
        return f"{subject.identifier} (no number)"
    return f"{subject.identifier}  {name}" if name else subject.identifier


def identifier_sort_key(subject: Subject) -> tuple:
    """Sort numbers by value, before other text."""
    if subject.identifier.isdecimal():
        return (0, int(subject.identifier), subject.channel_hz or 0)
    return (1, subject.channel_hz or 0, subject.identifier.lower())


def blend_colors(first: str, second: str, fraction: float) -> str:
    channels = (
        round(
            int(first[i:i + 2], 16)
            + (int(second[i:i + 2], 16) - int(first[i:i + 2], 16)) * fraction
        )
        for i in (1, 3, 5)
    )
    return "#" + "".join(f"{channel:02x}" for channel in channels)


# ------------------------------------------------------------
# Opening files
# ------------------------------------------------------------

def play_file(path: str) -> None:
    """Open a recording in the system's default player."""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        run_detached(["open" if sys.platform == "darwin" else "xdg-open", path])


def show_file_in_folder(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(f'explorer /select,"{os.path.normpath(path)}"')
    elif sys.platform == "darwin":
        run_detached(["open", "-R", path])
    else:
        run_detached(["xdg-open", os.path.dirname(path)])


def run_detached(command: list[str]) -> None:
    process = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    threading.Thread(target=process.wait, daemon=True).start()


# ------------------------------------------------------------
# Background queries
# ------------------------------------------------------------

class QueryWorker:
    """
    Runs queries on one thread with its own read connection.

    Only the newest request matters: submitting another one interrupts the
    current query and drops its result.
    """

    def __init__(self, database_path: Path, result_queue: queue.Queue):
        self._database_path = Path(database_path)
        self._result_queue = result_queue
        self._condition = threading.Condition()
        self._pending: Optional[tuple] = None
        self._latest_request = 0
        self._is_running = False
        self._is_closed = False
        self._connection: Optional[sqlite3.Connection] = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def submit(
        self,
        work: Callable[[sqlite3.Connection], Any],
        on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None],
    ) -> None:
        with self._condition:
            self._latest_request += 1
            self._pending = (self._latest_request, work, on_done, on_error)
            if self._is_running and self._connection is not None:
                self._connection.interrupt()
            self._condition.notify()

    def cancel(self) -> None:
        """Drop the current request and its result."""
        with self._condition:
            self._latest_request += 1
            self._pending = None
            if self._is_running and self._connection is not None:
                self._connection.interrupt()

    def is_latest(self, request: int) -> bool:
        return request == self._latest_request and not self._is_closed

    def close(self) -> None:
        with self._condition:
            self._is_closed = True
            if self._is_running and self._connection is not None:
                self._connection.interrupt()
            self._condition.notify()
        self._thread.join(timeout=2)

    def _run(self) -> None:
        while True:
            with self._condition:
                while self._pending is None and not self._is_closed:
                    self._condition.wait()
                if self._is_closed:
                    if self._connection is not None:
                        self._connection.close()
                    return
                request, work, on_done, on_error = self._pending
                self._pending = None
                self._is_running = True
            try:
                if self._connection is None:
                    self._connection = open_index_for_reading(self._database_path)
                result, callback = work(self._connection), on_done
            except Exception as query_error:
                result, callback = query_error, on_error
            with self._condition:
                self._is_running = False
            self._result_queue.put((self, request, callback, result))


# ------------------------------------------------------------
# Widgets
# ------------------------------------------------------------

@dataclass(frozen=True)
class Column:
    title: str
    width: int
    text: Callable[[Any], str]
    sort_key: Callable[[Any], Any]
    is_number: bool = False  # Right-aligned, and largest first on the first click.


class Table(ttk.Frame):
    """A Treeview with sortable columns that fills in without blocking."""

    def __init__(self, parent, columns: list[Column], palette: Palette,
                 on_open: Callable[[Any], None], sort_column: int = 0,
                 opens_on_double_click: bool = False, allows_many: bool = False):
        super().__init__(parent, style="Explorer.TFrame")
        self.columns = columns
        self.rows: list = []
        self._on_open = on_open
        self._sort_column = sort_column
        self._is_descending = columns[sort_column].is_number
        self._fill_job: Optional[str] = None

        self.tree = ttk.Treeview(
            self, columns=[str(i) for i in range(len(columns))], show="headings",
            selectmode="extended" if allows_many else "browse", style="Explorer.Treeview",
        )
        vertical_scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.tree.yview)
        horizontal_scrollbar = ttk.Scrollbar(self, orient="horizontal", command=self.tree.xview)
        self.tree.configure(
            yscrollcommand=vertical_scrollbar.set, xscrollcommand=horizontal_scrollbar.set
        )
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vertical_scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal_scrollbar.grid(row=1, column=0, sticky="ew")
        self.tree.tag_configure("missing", foreground=palette.muted)

        for index, column in enumerate(columns):
            self.tree.column(
                str(index), width=column.width, minwidth=40, stretch=index == 0,
                anchor="e" if column.is_number else "w",
            )
            self.tree.heading(
                str(index), anchor="e" if column.is_number else "w",
                command=lambda index=index: self.sort_by(index),
            )
        self._update_headings()
        self.tree.bind(
            "<Double-1>" if opens_on_double_click else "<ButtonRelease-1>", self._handle_click
        )
        self.tree.bind("<Return>", lambda _event: self._open_selected())

    def set_rows(self, rows: list) -> None:
        self.rows = list(rows)
        self._sort_rows()
        self._show_from_start()

    def append_rows(self, rows: list) -> None:
        """Add rows at the end, keeping the order they came in."""
        start = len(self.rows)
        self.rows.extend(rows)
        if self._fill_job is None:
            self._fill(start)

    def sort_by(self, index: int) -> None:
        if index == self._sort_column:
            self._is_descending = not self._is_descending
        else:
            self._sort_column = index
            self._is_descending = self.columns[index].is_number
        self._update_headings()
        self._sort_rows()
        self._show_from_start()

    def row_at(self, item: str) -> Any:
        return self.rows[int(item)] if item else None

    def selected_rows(self) -> list:
        return [self.row_at(item) for item in self.tree.selection()]

    def replace_row(self, index: int, row: Any) -> None:
        """Update one row in place, without sorting again."""
        self.rows[index] = row
        if self.tree.exists(str(index)):
            self.tree.item(str(index), values=[column.text(row) for column in self.columns])

    def select_row(self, is_wanted: Callable[[Any], bool]) -> None:
        """Highlight a row if it is already in the table."""
        for index, row in enumerate(self.rows):
            if is_wanted(row):
                if self.tree.exists(str(index)):
                    self.tree.selection_set(str(index))
                    self.tree.see(str(index))
                return
        self.tree.selection_set(())

    def _sort_rows(self) -> None:
        self.rows.sort(
            key=self.columns[self._sort_column].sort_key, reverse=self._is_descending
        )

    def _update_headings(self) -> None:
        for index, column in enumerate(self.columns):
            arrow = ""
            if index == self._sort_column:
                arrow = " ▼" if self._is_descending else " ▲"
            self.tree.heading(str(index), text=column.title + arrow)

    def _show_from_start(self) -> None:
        if self._fill_job is not None:
            self.after_cancel(self._fill_job)
            self._fill_job = None
        self.tree.delete(*self.tree.get_children())
        self.tree.yview_moveto(0)
        self._fill(0)

    def _fill(self, start: int) -> None:
        end = min(start + TABLE_ROWS_PER_STEP, len(self.rows))
        for index in range(start, end):
            row = self.rows[index]
            self.tree.insert(
                "", "end", iid=str(index),
                values=[column.text(row) for column in self.columns],
                tags=("missing",) if getattr(row, "is_missing", False) else (),
            )
        self._fill_job = None
        if end < len(self.rows):
            self._fill_job = self.after(5, self._fill, end)

    def _handle_click(self, event) -> None:
        if self.tree.identify_region(event.x, event.y) == "cell":
            self._open_selected()

    def _open_selected(self) -> None:
        selection = self.tree.selection()
        if selection:
            self._on_open(self.row_at(selection[0]))


class Tooltip:
    """Shows a short text while the pointer rests on a widget."""

    def __init__(self, widget, text: str, palette: Palette):
        self._widget, self._text, self._palette = widget, text, palette
        self._window: Optional[tk.Toplevel] = None
        widget.bind("<Enter>", self._show, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def _show(self, _event) -> None:
        if self._window is not None:
            return
        self._window = tk.Toplevel(self._widget)
        self._window.wm_overrideredirect(True)
        self._window.wm_geometry(
            f"+{self._widget.winfo_rootx()}"
            f"+{self._widget.winfo_rooty() + self._widget.winfo_height() + 4}"
        )
        tk.Label(
            self._window, text=self._text, justify="left", wraplength=380, padx=8, pady=6,
            background=self._palette.field, foreground=self._palette.text,
            relief="solid", borderwidth=1,
        ).pack()

    def _hide(self, _event) -> None:
        if self._window is not None:
            self._window.destroy()
            self._window = None


class Chart(tk.Canvas):
    """A canvas that redraws on resize and describes the cell under the pointer."""

    def __init__(self, parent, palette: Palette, height: int, title: str):
        super().__init__(
            parent, height=height, background=palette.background, highlightthickness=0
        )
        self.palette = palette
        self.title = title
        self.font = tkfont.nametofont("TkSmallCaptionFont")
        self.line_height = self.font.metrics("linespace")
        self._hover_text = ""
        self.bind("<Configure>", lambda _event: self.redraw())
        self.bind("<Motion>", lambda event: self._set_hover(self.describe(event.x, event.y)))
        self.bind("<Leave>", lambda _event: self._set_hover(""))

    def _set_hover(self, text: str) -> None:
        if text != self._hover_text:
            self._hover_text = text
            self.itemconfigure("caption", text=self._caption())

    def _caption(self) -> str:
        return f"{self.title}   {self._hover_text}" if self._hover_text else self.title

    def write(self, x, y, text, anchor="nw", **options) -> None:
        options.setdefault("fill", self.palette.muted)
        self.create_text(x, y, text=text, anchor=anchor, font=self.font, **options)

    def redraw(self) -> None:
        self.delete("all")
        self.write(0, 0, self._caption(), fill=self.palette.text, tags="caption")
        self.draw(self.winfo_width(), self.winfo_height())

    def draw(self, width: int, height: int) -> None:
        raise NotImplementedError

    def describe(self, x: int, y: int) -> str:
        raise NotImplementedError


class HourHeatmap(Chart):
    """Recordings by weekday and hour."""

    def __init__(self, parent, palette: Palette):
        super().__init__(parent, palette, 190, "Recordings by weekday and hour")
        self.counts: dict[tuple[int, int], int] = {}
        self.left = self.font.measure("Wed") + 8
        self.top = self.line_height + 6

    def set_counts(self, counts: dict) -> None:
        self.counts = counts
        self.redraw()

    def _cell_size(self, width: int, height: int) -> tuple[float, float]:
        return (
            max(1.0, (width - self.left - 2) / 24),
            max(1.0, (height - self.top - self.line_height - 4) / 7),
        )

    def draw(self, width: int, height: int) -> None:
        cell_width, cell_height = self._cell_size(width, height)
        highest = max(self.counts.values(), default=0)
        for weekday, name in enumerate(WEEKDAY_NAMES):
            y = self.top + weekday * cell_height
            self.write(self.left - 6, y + cell_height / 2, name, anchor="e")
            for hour in range(24):
                count = self.counts.get((weekday, hour), 0)
                # Rare activity stays visible next to busy hours.
                strength = 0.2 + 0.8 * count / highest if count else 0
                x = self.left + hour * cell_width
                self.create_rectangle(
                    x, y, x + cell_width - 1, y + cell_height - 1, width=0,
                    fill=blend_colors(self.palette.field, self.palette.accent, strength),
                )
        for hour in range(0, 24, 3):
            self.write(
                self.left + hour * cell_width, self.top + 7 * cell_height + 2, f"{hour:02d}:00"
            )

    def describe(self, x: int, y: int) -> str:
        cell_width, cell_height = self._cell_size(self.winfo_width(), self.winfo_height())
        hour = int((x - self.left) // cell_width)
        weekday = int((y - self.top) // cell_height)
        if not (0 <= hour < 24 and 0 <= weekday < 7):
            return ""
        count = self.counts.get((weekday, hour), 0)
        return f"{WEEKDAY_NAMES[weekday]} {hour:02d}:00-{(hour + 1) % 24:02d}:00: {count:,}"


class DayTimeline(Chart):
    """Recordings per day between the first and last day heard."""

    def __init__(self, parent, palette: Palette):
        super().__init__(parent, palette, 130, "Recordings per day")
        self.counts: dict[str, int] = {}
        self.first_day: Optional[date] = None
        self.day_count = 0

    def set_counts(self, counts: dict) -> None:
        self.counts = counts
        self.first_day = None
        self.day_count = 0
        if counts:
            self.first_day = date.fromisoformat(min(counts))
            self.day_count = (date.fromisoformat(max(counts)) - self.first_day).days + 1
        self.redraw()

    def _days_per_bar(self) -> int:
        """Group days when there is less than one pixel for each."""
        return max(1, -(-self.day_count // max(1, self.winfo_width() - 2)))

    def _bar(self, index: int) -> tuple[date, date, int]:
        days_per_bar = self._days_per_bar()
        first = self.first_day + timedelta(days=index * days_per_bar)
        days = [first + timedelta(days=i) for i in range(days_per_bar)]
        return first, days[-1], sum(self.counts.get(day.isoformat(), 0) for day in days)

    def _bar_count(self) -> int:
        return -(-self.day_count // self._days_per_bar())

    def draw(self, width: int, height: int) -> None:
        top, bottom = self.line_height + 6, height - self.line_height - 4
        self.create_line(0, bottom, width, bottom, fill=self.palette.border)
        if self.first_day is None:
            return
        bar_count = self._bar_count()
        bars = [self._bar(index)[2] for index in range(bar_count)]
        highest = max(bars)
        bar_width = min(24.0, (width - 2) / bar_count)
        for index, count in enumerate(bars):
            if count:
                x = index * bar_width
                bar_height = max(2, (bottom - top) * count / highest)
                self.create_rectangle(
                    x, bottom - bar_height, x + max(1, bar_width - (bar_width > 3)), bottom,
                    width=0, fill=self.palette.accent,
                )
        last_day = self.first_day + timedelta(days=self.day_count - 1)
        self.write(0, bottom + 2, self.first_day.isoformat())
        if self.day_count > 1:
            end = max(bar_count * bar_width, 2.4 * self.font.measure(last_day.isoformat()))
            self.write(min(end, width), bottom + 2, last_day.isoformat(), anchor="ne")
        self.write(width, 0, f"highest: {highest:,}", anchor="ne")

    def describe(self, x: int, y: int) -> str:
        if self.first_day is None:
            return ""
        bar_count = self._bar_count()
        index = int(x // min(24.0, (self.winfo_width() - 2) / bar_count))
        if not 0 <= index < bar_count:
            return ""
        first, last, count = self._bar(index)
        days = first.isoformat() if first == last else f"{first} to {last}"
        return f"{days}: {count:,}"


# ------------------------------------------------------------
# Table columns
# ------------------------------------------------------------

def count_column(title: str, width: int, field_name: str) -> Column:
    return Column(
        title, width, lambda row: f"{getattr(row, field_name):,}",
        lambda row: getattr(row, field_name), is_number=True,
    )


def time_column(title: str, field_name: str) -> Column:
    return Column(
        title, 135, lambda row: getattr(row, field_name)[:16],
        lambda row: getattr(row, field_name), is_number=True,
    )


NAME_COLUMN = Column("Name", 170, lambda row: row.name, lambda row: row.name.lower())
SYSTEM_COLUMN = Column(
    "System", 100, lambda row: row.subject.system, lambda row: row.subject.system.lower()
)
TALKGROUP_ID_COLUMN = Column(
    "TGID / freq.", 135, lambda row: row.subject.label,
    lambda row: identifier_sort_key(row.subject),
)
RADIO_COLUMN = Column(
    "Radio", 170, lambda row: format_radio(row.subject, row.name),
    lambda row: identifier_sort_key(row.subject),
)
SHARE_COLUMN = Column(
    "Share", 65, lambda row: f"{row.share:.1%}", lambda row: row.share, is_number=True
)
AIRTIME_COLUMN = Column(
    "Airtime", 95, lambda row: format_duration(row.airtime), lambda row: row.airtime,
    is_number=True,
)
AIRTIME_PER_DAY_COLUMN = Column(
    "Per day", 90, lambda row: format_average(row.airtime / row.days_heard),
    lambda row: row.airtime / row.days_heard, is_number=True,
)

TALKGROUP_LIST_COLUMNS = [
    NAME_COLUMN, TALKGROUP_ID_COLUMN, SYSTEM_COLUMN,
    count_column("Recordings", 110, "recordings"),
    AIRTIME_COLUMN, AIRTIME_PER_DAY_COLUMN,
    count_column("Radios", 75, "radios"),
    count_column("Days", 55, "days_heard"),
    time_column("Last heard", "last_heard"),
]
RADIO_LIST_COLUMNS = [
    RADIO_COLUMN, SYSTEM_COLUMN,
    count_column("Recordings", 110, "recordings"),
    AIRTIME_COLUMN, AIRTIME_PER_DAY_COLUMN,
    count_column("Talkgroups", 105, "talkgroups"),
    count_column("Days", 55, "days_heard"),
    time_column("Last heard", "last_heard"),
]
RELATED_RADIO_COLUMNS = [
    RADIO_COLUMN, count_column("Recordings", 110, "recordings"),
    time_column("Last heard", "last_heard"),
]
RELATED_TALKGROUP_COLUMNS = [
    NAME_COLUMN, TALKGROUP_ID_COLUMN, count_column("Recordings", 110, "recordings"),
    SHARE_COLUMN, time_column("First heard", "first_heard"),
    time_column("Last heard", "last_heard"),
]
RECORDING_COLUMNS = [
    Column("Started", 145, lambda row: row.started_at, lambda row: row.started_at,
           is_number=True),
    Column("Length", 70, lambda row: format_duration(row.duration),
           lambda row: row.duration or 0, is_number=True),
    Column("Transcript", 330, format_transcript, lambda row: (row.transcript or "").lower()),
    Column("Channel", 170, lambda row: row.channel, lambda row: row.channel.lower()),
    Column("TGID / freq.", 135, lambda row: row.talkgroup, lambda row: row.talkgroup),
    Column("Radios", 160, lambda row: row.radios, lambda row: row.radios.lower()),
    Column("File", 220,
           lambda row: ("(missing) " if row.is_missing else "") + os.path.basename(row.path),
           lambda row: row.path),
]


# ------------------------------------------------------------
# Explorer
# ------------------------------------------------------------

class ExplorerPanel(ttk.Frame):
    def __init__(self, parent, database_path: Path, use_dark_mode: bool,
                 is_index_busy: Callable[[], bool] = lambda: False):
        self.palette = DARK_PALETTE if use_dark_mode else LIGHT_PALETTE
        self._configure_styles(use_dark_mode)
        super().__init__(parent, style="Explorer.TFrame")

        self.database_path = Path(database_path)
        self.is_index_busy = is_index_busy  # True while a scan is writing.
        self.is_applying_names = False
        self._names_dialog: Optional[tk.Toplevel] = None
        self._words_dialog: Optional[tk.Toplevel] = None
        self.filters = Filters()
        self.list_kind = "talkgroup"
        self.subject: Optional[Subject] = None
        self.details: Optional[SubjectDetails] = None
        self.history: list[Subject] = []
        self.history_position = -1

        self._system_departments: dict[str, list[str]] = {}
        self._list_cache = queries.ListCache()
        self._coverage_cache = queries.CoverageCache()  # Used by the details thread.
        self._result_queue: queue.Queue = queue.Queue()
        # Separate threads, so a slow list never delays details.
        self._list_worker = QueryWorker(self.database_path, self._result_queue)
        self._details_worker = QueryWorker(self.database_path, self._result_queue)
        self._search_job: Optional[str] = None
        self._speech_job: Optional[SpeechJob] = None
        self._speech_thread: Optional[threading.Thread] = None
        self._new_transcripts: dict[int, Transcript] = {}  # By recording, for this job
        self._is_preparing = False
        self._has_loaded = False
        self._is_closed = False

        self._build_filter_bar()
        self._build_panes()
        self._update_navigation()
        self._show_details(None)
        self.bind("<Map>", self._handle_first_display)
        self._poll_job = self.after(RESULT_POLL_MILLISECONDS, self._poll_results)

    # -------------------------
    # Construction
    # -------------------------

    def _configure_styles(self, use_dark_mode: bool) -> None:
        palette = self.palette
        style = ttk.Style()
        if use_dark_mode:
            style.theme_use("clam")  # Native themes ignore most colors.
        row_height = tkfont.nametofont("TkDefaultFont").metrics("linespace") + 6
        style.configure("Explorer.Treeview", rowheight=row_height)
        if not use_dark_mode:
            self.palette = replace(
                palette, background=style.lookup("TFrame", "background") or palette.background
            )
            return

        style.configure("Explorer.TFrame", background=palette.background)
        style.configure(
            "Explorer.TLabel", background=palette.background, foreground=palette.text
        )
        style.configure(
            "Explorer.Treeview", background=palette.field, fieldbackground=palette.field,
            foreground=palette.text, bordercolor=palette.border, borderwidth=0,
            lightcolor=palette.border, darkcolor=palette.border,
        )
        selected = [("selected", palette.accent)]
        style.map("Explorer.Treeview", background=selected, foreground=[("selected", "#ffffff")])
        hover = blend_colors(palette.border, palette.text, 0.15)
        for name in (
            "Explorer.Treeview.Heading", "Explorer.TButton", "Explorer.Toolbutton",
            "Explorer.TNotebook.Tab", "Explorer.TCombobox", "Explorer.TEntry",
        ):
            style.configure(
                name, background=palette.border, foreground=palette.text,
                fieldbackground=palette.field, bordercolor=palette.border,
                lightcolor=palette.border, darkcolor=palette.border,
                arrowcolor=palette.text, insertcolor=palette.text, relief="flat",
            )
            style.map(
                name,
                background=[("disabled", palette.background), ("selected", palette.accent),
                            ("active", hover)],
                foreground=[("disabled", palette.muted), ("selected", "#ffffff")],
                fieldbackground=[("readonly", palette.field)],
            )
        style.configure(
            "Explorer.TNotebook", background=palette.background, bordercolor=palette.border,
            lightcolor=palette.background, darkcolor=palette.background,
        )
        style.map(
            "Explorer.TNotebook.Tab",
            **{name: [("selected", palette.accent)] for name in ("lightcolor", "bordercolor")},
        )
        style.map("Explorer.Treeview", bordercolor=[("focus", palette.border)])
        style.configure("Explorer.TPanedwindow", background=palette.background)
        for orientation in ("Vertical", "Horizontal"):
            style.configure(
                f"{orientation}.TScrollbar", background=palette.border,
                troughcolor=palette.field, bordercolor=palette.field,
                arrowcolor=palette.text, lightcolor=palette.border, darkcolor=palette.border,
            )
            style.map(f"{orientation}.TScrollbar", background=[("disabled", palette.field)])
        for option, color in (
            ("background", palette.field), ("foreground", palette.text),
            ("selectBackground", palette.accent), ("selectForeground", "#ffffff"),
        ):
            self_root = tk._get_default_root()  # The style is shared the same way.
            self_root.option_add(f"*TCombobox*Listbox.{option}", color)

    def _label(self, parent, text: str = "", **options) -> ttk.Label:
        return ttk.Label(parent, text=text, style="Explorer.TLabel", **options)

    def _button(self, parent, text: str, command, **options) -> ttk.Button:
        return ttk.Button(
            parent, text=text, command=command, style="Explorer.TButton", **options
        )

    def _build_filter_bar(self) -> None:
        bar = ttk.Frame(self, style="Explorer.TFrame")
        bar.pack(fill="x", padx=8, pady=(8, 4))
        # Packed first, so a narrow window cannot hide it.
        names_button = self._button(bar, "Names...", self.open_names_dialog)
        names_button.pack(side="right")

        self.system_box = ttk.Combobox(
            bar, state="readonly", width=13, style="Explorer.TCombobox", values=[ANY_CHOICE]
        )
        self.department_box = ttk.Combobox(
            bar, state="readonly", width=16, style="Explorer.TCombobox", values=[ANY_CHOICE]
        )
        self.first_day_entry = ttk.Entry(bar, width=10, style="Explorer.TEntry")
        self.last_day_entry = ttk.Entry(bar, width=10, style="Explorer.TEntry")
        self.search_entry = ttk.Entry(bar, width=13, style="Explorer.TEntry")
        self.said_entry = ttk.Entry(bar, width=13, style="Explorer.TEntry")
        self._default_entry_color = self.palette.text
        for text, widget in (
            ("System", self.system_box), ("Department", self.department_box),
            ("From", self.first_day_entry), ("To", self.last_day_entry),
            ("Search", self.search_entry), ("Said", self.said_entry),
        ):
            self._label(bar, text).pack(side="left", padx=(0, 4))
            widget.pack(side="left", padx=(0, 8))
        self._button(bar, "Reset", self.reset_filters).pack(side="left")
        Tooltip(
            names_button, "Merge different spellings of systems, departments and channels",
            self.palette,
        )

        date_hint = "YYYY-MM-DD, inclusive. Leave empty for no limit."
        Tooltip(self.first_day_entry, date_hint, self.palette)
        Tooltip(self.last_day_entry, date_hint, self.palette)
        Tooltip(self.search_entry, "Name, TGID or UID", self.palette)
        Tooltip(
            self.said_entry,
            "Show only recordings in which these words were said, one after another."
            " Finds only what has been transcribed.",
            self.palette,
        )

        self.system_box.bind("<<ComboboxSelected>>", self._handle_system_choice)
        self.department_box.bind("<<ComboboxSelected>>", lambda _event: self._apply_filters())
        for entry in (self.first_day_entry, self.last_day_entry):
            entry.bind("<Return>", lambda _event: self._apply_filters())
            entry.bind("<FocusOut>", lambda _event: self._apply_filters())
        for entry in (self.search_entry, self.said_entry):
            entry.bind("<KeyRelease>", self._handle_search_key)
        self._reset_filter_widgets()

    def _build_panes(self) -> None:
        self.status_label = self._label(self)
        self.status_label.pack(side="bottom", fill="x", padx=8, pady=(2, 6))

        panes = ttk.Panedwindow(self, orient="horizontal", style="Explorer.TPanedwindow")
        panes.pack(fill="both", expand=True, padx=8, pady=4)
        list_pane = ttk.Frame(panes, style="Explorer.TFrame", width=470)
        details_pane = ttk.Frame(panes, style="Explorer.TFrame", width=600)
        for pane in (list_pane, details_pane):
            pane.pack_propagate(False)
        panes.add(list_pane, weight=2)
        panes.add(details_pane, weight=3)

        list_bar = ttk.Frame(list_pane, style="Explorer.TFrame")
        list_bar.pack(fill="x", pady=(0, 4))
        self.list_kind_variable = tk.StringVar(self, self.list_kind)
        for text, kind in (("Talkgroups", "talkgroup"), ("Radios", "radio")):
            ttk.Radiobutton(
                list_bar, text=text, value=kind, variable=self.list_kind_variable,
                style="Explorer.Toolbutton" if self.palette is DARK_PALETTE else "Toolbutton",
                command=lambda: self.show_list(self.list_kind_variable.get()),
            ).pack(side="left", padx=(0, 4), ipadx=6, ipady=2)
        self.list_export_button = self._button(
            list_bar, "Export CSV", lambda: self._export_table(self.list_table, self.list_kind + "s")
        )
        self.list_export_button.pack(side="right")

        def open_row(row) -> None:
            self.open_subject(row.subject)

        self.list_tables = {
            "talkgroup": Table(list_pane, TALKGROUP_LIST_COLUMNS, self.palette, open_row, 3),
            "radio": Table(list_pane, RADIO_LIST_COLUMNS, self.palette, open_row, 2),
        }
        self.list_table.pack(fill="both", expand=True)

        details_bar = ttk.Frame(details_pane, style="Explorer.TFrame")
        details_bar.pack(fill="x", padx=(8, 0))
        self.back_button = self._button(details_bar, "◀ Back", lambda: self._go(-1))
        self.back_button.pack(side="left", padx=(0, 4))
        self.forward_button = self._button(details_bar, "Forward ▶", lambda: self._go(1))
        self.forward_button.pack(side="left", padx=(0, 10))
        self.details_export_button = self._button(
            details_bar, "Export CSV", self._export_details_table
        )
        self.details_export_button.pack(side="right")
        self.transcribe_button = self._button(
            details_bar, "Transcribe", self._toggle_transcription
        )
        self.transcribe_button.pack(side="right", padx=(0, 4))
        Tooltip(
            self.transcribe_button,
            "Turn the speech on this talkgroup or radio into text, newest first, within"
            " the filters. Runs on this computer. Recordings under"
            f" {MINIMUM_SECONDS:.0f} second and finished ones are left out.",
            self.palette,
        )
        self.words_button = self._button(details_bar, "Words...", self.open_words_dialog)
        self.words_button.pack(side="right", padx=(0, 4))
        Tooltip(
            self.words_button,
            "Tell the speech model which words to expect on this system, and redo"
            " transcripts with them",
            self.palette,
        )
        self.transcription_label = self._label(details_pane)

        title_font = tkfont.nametofont("TkDefaultFont").copy()
        title_font.configure(weight="bold", size=title_font.cget("size") + 3)
        self._title_font = title_font  # Tk forgets fonts that Python has dropped.
        self.title_label = self._label(details_pane, font=title_font)
        self.title_label.pack(fill="x", padx=(8, 0), pady=(6, 0))
        self.summary_label = self._label(details_pane, justify="left")
        self.summary_label.pack(fill="x", padx=(8, 0), pady=(2, 6))
        self.summary_label.bind(
            "<Configure>",
            lambda event: self.summary_label.configure(wraplength=max(200, event.width - 8)),
        )
        Tooltip(self.summary_label, COVERAGE_NOTE, self.palette)

        self.details_tabs = ttk.Notebook(details_pane, style=(
            "Explorer.TNotebook" if self.palette is DARK_PALETTE else "TNotebook"
        ))
        self.details_tabs.pack(fill="both", expand=True, padx=(8, 0))
        activity_tab, self.related_tab, recordings_tab = (
            ttk.Frame(self.details_tabs, style="Explorer.TFrame") for _ in range(3)
        )
        self.details_tabs.add(activity_tab, text="Activity")
        self.details_tabs.add(self.related_tab, text="Radios")
        self.details_tabs.add(recordings_tab, text="Recordings")
        self.details_tabs.bind(
            "<<NotebookTabChanged>>", lambda _event: self._update_export_button()
        )

        self.heatmap = HourHeatmap(activity_tab, self.palette)
        self.heatmap.pack(fill="both", expand=True, padx=6, pady=(8, 4))
        self.timeline = DayTimeline(activity_tab, self.palette)
        self.timeline.pack(fill="both", expand=True, padx=6, pady=(4, 8))

        self.related_tables = {
            "talkgroup": Table(
                self.related_tab, RELATED_RADIO_COLUMNS, self.palette, open_row, 1
            ),
            "radio": Table(
                self.related_tab, RELATED_TALKGROUP_COLUMNS, self.palette, open_row, 2
            ),
        }

        self.load_more_button = self._button(recordings_tab, "Load more", self._load_more)
        self.load_more_button.pack(side="bottom", pady=4)
        self.transcript_text = tk.Text(
            recordings_tab, height=3, wrap="word", state="disabled", relief="flat",
            font="TkDefaultFont", padx=6, pady=4, highlightthickness=0,
            background=self.palette.field, foreground=self.palette.text,
        )
        self.transcript_text.pack(side="bottom", fill="x", pady=(4, 0))
        self.recordings_table = Table(
            recordings_tab, RECORDING_COLUMNS, self.palette, self._play_recording,
            opens_on_double_click=True,
        )
        self.recordings_table.pack(fill="both", expand=True)
        self.recordings_table.tree.bind(
            "<<TreeviewSelect>>", lambda _event: self._show_full_transcript()
        )
        self.recording_menu = tk.Menu(self, tearoff=False)
        self.recording_menu.add_command(label="Play")
        self.recording_menu.add_command(label="Show in folder")
        for button in ("<Button-2>", "<Button-3>") if sys.platform == "darwin" else ("<Button-3>",):
            self.recordings_table.tree.bind(button, self._show_recording_menu)

    @property
    def list_table(self) -> Table:
        return self.list_tables[self.list_kind]

    # -------------------------
    # Loading
    # -------------------------

    def _handle_first_display(self, _event) -> None:
        if not self._has_loaded:
            self.refresh()

    def refresh(self) -> None:
        """Reload everything, for example after a scan."""
        if self._is_closed:
            return
        if not self.database_path.exists():
            self._set_status("Nothing indexed yet. Run Analyze on a recordings folder first.")
            return
        if self._is_preparing:
            return
        try:
            must_prepare = needs_preparation(self.database_path)
        except sqlite3.Error as index_error:
            self._show_error(index_error)
            return
        if must_prepare:
            self._prepare_index()
            return
        self._has_loaded = True
        self._load_list(with_filter_choices=True)
        if self.subject is not None:
            self._load_details()
        else:
            # Prepare what the first details need while the list is loading.
            self._details_worker.submit(
                self._coverage_cache.load, lambda _coverage: None, self._show_error
            )

    def _prepare_index(self) -> None:
        """Bring an index from an older version up to date, then load it."""
        if self.is_index_busy():
            self._set_status("Waiting for the scan to finish...")
            return  # The scan does the same, and refreshes this panel at the end.

        def show_result(error: Optional[Exception] = None) -> None:
            self._is_preparing = False
            if error is not None:
                self._show_error(error)
            else:
                self.refresh()

        self._is_preparing = True
        self._set_status("Updating the index for this version...")
        self.run_in_background(
            lambda: open_index(self.database_path).close(), show_result, show_result
        )

    def _load_list(self, with_filter_choices: bool = False) -> None:
        kind, filters = self.list_kind, self.filters
        needs_choices = with_filter_choices or not self._system_departments
        self._set_status("Loading list...")

        def work(connection):
            choices = queries.load_filter_choices(connection) if needs_choices else None
            return kind, choices, self._list_cache.load(connection, kind, filters)

        self._list_worker.submit(work, self._show_list_rows, self._show_error)

    def _show_list_rows(self, result) -> None:
        kind, choices, rows = result
        if choices is not None:
            self._system_departments = choices
            self.system_box.configure(values=[ANY_CHOICE] + [s for s in choices if s])
            self._update_department_choices()
        self.list_tables[kind].set_rows(rows)
        self._select_current_subject()
        noun = kind if len(rows) == 1 else kind + "s"
        self._set_status(f"{len(rows):,} {noun}")

    def _load_details(self) -> None:
        subject, filters = self.subject, self.filters
        self.summary_label.configure(text="Loading...")
        self.load_more_button.state(["disabled"])

        def work(connection):
            return (
                queries.load_details(connection, subject, filters, self._coverage_cache),
                queries.load_recordings(connection, subject, filters),
            )

        self._details_worker.submit(
            work, lambda result: self._show_details(*result), self._show_error
        )

    def _load_more(self) -> None:
        if not self.recordings_table.rows:
            return
        subject, filters = self.subject, self.filters
        oldest = min(
            self.recordings_table.rows, key=lambda row: (row.started_at, row.recording_id)
        )
        self.load_more_button.state(["disabled"])
        self._details_worker.submit(
            lambda connection: queries.load_recordings(connection, subject, filters, oldest),
            self._append_recordings,
            self._show_error,
        )

    def _append_recordings(self, rows: list) -> None:
        self.recordings_table.append_rows(self._add_new_transcripts(rows))
        self._update_load_more()

    def _poll_results(self) -> None:
        try:
            while True:
                worker, request, callback, result = self._result_queue.get_nowait()
                if worker is None or worker.is_latest(request):
                    callback(result)
        except queue.Empty:
            pass
        if not self._is_closed:
            self._poll_job = self.after(RESULT_POLL_MILLISECONDS, self._poll_results)

    def _show_error(self, error: Exception) -> None:
        self._set_status(f"Could not read the index: {error}", is_error=True)

    def _set_status(self, text: str, is_error: bool = False) -> None:
        self.status_label.configure(
            text=text, foreground=self.palette.error if is_error else self.palette.text
        )

    def run_in_background(
        self, work: Callable[[], Any], on_done: Callable[[Any], None],
        on_error: Callable[[Exception], None],
    ) -> threading.Thread:
        """Run work on its own thread and hand the result to the GUI thread."""

        def run() -> None:
            try:
                message = (on_done, work())
            except Exception as work_error:
                message = (on_error, work_error)
            self._send_to_window(*message)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return thread

    def _send_to_window(self, callback: Callable[[Any], None], result: Any) -> None:
        """Call back on the GUI thread. May be used from any thread."""
        self._result_queue.put((None, 0, callback, result))

    # -------------------------
    # Name rules
    # -------------------------

    def open_names_dialog(self) -> None:
        from sdsorter_names_dialog import NamesDialog  # It imports this module.

        if not self.database_path.exists():
            self._set_status("Nothing indexed yet. Run Analyze on a recordings folder first.")
            return
        if self._names_dialog is not None and self._names_dialog.winfo_exists():
            self._names_dialog.lift()
            return
        self._names_dialog = NamesDialog(self)

    def reload_after_renaming(self) -> None:
        """Start over, because the open talkgroup or radio may have a new name."""
        self._details_worker.cancel()
        self.subject = None
        self.history = []
        self.history_position = -1
        self._update_navigation()
        self._show_details(None)
        self._reset_filter_widgets()
        self.filters = Filters()
        self.refresh()

    # -------------------------
    # Filters
    # -------------------------

    def _handle_system_choice(self, _event) -> None:
        self.department_box.set(ANY_CHOICE)
        self._update_department_choices()
        self._apply_filters()

    def _update_department_choices(self) -> None:
        system = self.system_box.get()
        departments = {
            department
            for name, names in self._system_departments.items()
            if system in (ANY_CHOICE, name)
            for department in names
        }
        self.department_box.configure(values=[ANY_CHOICE] + sorted(departments, key=str.lower))

    def _handle_search_key(self, _event) -> None:
        if self._search_job is not None:
            self.after_cancel(self._search_job)
        self._search_job = self.after(SEARCH_DELAY_MILLISECONDS, self._apply_filters)

    def _read_day(self, entry: ttk.Entry) -> Optional[str]:
        """Return the day, '' if empty, or None if it is not a valid date."""
        text = entry.get().strip()
        try:
            day = date.fromisoformat(text).isoformat() if text else ""
        except ValueError:
            day = None
        entry.configure(
            foreground=self.palette.error if day is None else self._default_entry_color
        )
        return day

    def _apply_filters(self) -> None:
        self._search_job = None
        first_day = self._read_day(self.first_day_entry)
        last_day = self._read_day(self.last_day_entry)
        if first_day is None or last_day is None:
            self._set_status("Dates must look like 2025-03-01.", is_error=True)
            return
        system, department = (
            "" if box.get() == ANY_CHOICE else box.get()
            for box in (self.system_box, self.department_box)
        )
        filters = Filters(
            system, department, first_day, last_day, self.search_entry.get().strip(),
            self.said_entry.get().strip(),
        )
        if filters == self.filters:
            return
        only_search_changed = replace(filters, search=self.filters.search) == self.filters
        self.filters = filters
        self._load_list()
        if self.subject is not None and not only_search_changed:
            self._load_details()

    def _reset_filter_widgets(self) -> None:
        self.system_box.set(ANY_CHOICE)
        self.department_box.set(ANY_CHOICE)
        for entry in (
            self.first_day_entry, self.last_day_entry, self.search_entry, self.said_entry
        ):
            entry.delete(0, "end")

    def reset_filters(self) -> None:
        self._reset_filter_widgets()
        self._update_department_choices()
        self._apply_filters()

    # -------------------------
    # Navigation
    # -------------------------

    def show_list(self, kind: str) -> None:
        if kind == self.list_kind:
            return
        self.list_table.pack_forget()
        self.list_kind = kind
        self.list_kind_variable.set(kind)
        self.list_table.pack(fill="both", expand=True)
        self._load_list()

    def open_subject(self, subject: Subject) -> None:
        if subject == self.subject:
            return
        del self.history[self.history_position + 1:]
        self.history.append(subject)
        self._go(1)

    def _go(self, step: int) -> None:
        position = self.history_position + step
        if not 0 <= position < len(self.history):
            return
        self.history_position = position
        self.subject = self.history[position]
        self._update_navigation()
        self._select_current_subject()
        self._load_details()

    def _update_navigation(self) -> None:
        for button, is_enabled in (
            (self.back_button, self.history_position > 0),
            (self.forward_button, self.history_position < len(self.history) - 1),
        ):
            button.state(["!disabled" if is_enabled else "disabled"])

    def _select_current_subject(self) -> None:
        self.list_table.select_row(lambda row: row.subject == self.subject)

    # -------------------------
    # Details
    # -------------------------

    def _show_details(self, details: Optional[SubjectDetails], recordings: list = ()) -> None:
        self.details = details
        for table in self.related_tables.values():
            table.pack_forget()
        if details is None:
            self.heatmap.set_counts({})
            self.timeline.set_counts({})
            self.recordings_table.set_rows([])
            self.title_label.configure(text="")
            self.summary_label.configure(text="Choose a talkgroup or radio from the list.")
            self._update_load_more()
            self._update_export_button()
            self._update_transcribe_button()
            return

        subject = details.subject
        if subject.kind == "talkgroup":
            title = f"{details.name or 'Talkgroup'}  {subject.label}"
            related_title = "Radios"
        else:
            title = f"Radio {format_radio(subject, details.name)}"
            related_title = "Talkgroups"
        self.title_label.configure(text=f"{title}  [{subject.system or 'no system'}]")
        self.summary_label.configure(text=self._build_summary(details))

        self.heatmap.set_counts(details.recordings_per_weekday_hour)
        self.timeline.set_counts(details.recordings_per_day)
        self.details_tabs.tab(
            self.related_tab, text=f"{related_title} ({len(details.related):,})"
        )
        related_table = self.related_tables[subject.kind]
        related_table.set_rows(details.related)
        related_table.pack(fill="both", expand=True)
        self.recordings_table.set_rows(self._add_new_transcripts(recordings))
        self._show_full_transcript()
        self._update_load_more()
        self._update_export_button()
        self._update_transcribe_button()

    def _build_summary(self, details: SubjectDetails) -> str:
        if not details.recordings:
            return "Not heard with the current filters."
        lines = [
            f"First heard {details.first_heard[:16]}, last heard {details.last_heard[:16]}",
            f"{details.recordings:,} recordings, "
            + describe_airtime(details.airtime, len(details.recordings_per_day)),
            describe_usual_hours(details.usual_hours),
        ]
        if details.bursts is not None:
            lines.append(describe_bursts(details.bursts))
        return "\n".join(lines)

    def _update_load_more(self) -> None:
        total = self.details.recordings if self.details else 0
        shown = len(self.recordings_table.rows)
        self.load_more_button.configure(text=f"Load more ({shown:,} of {total:,} shown)")
        self.load_more_button.state(["!disabled" if shown < total else "disabled"])

    # -------------------------
    # Recordings
    # -------------------------

    def _is_available(self, row) -> bool:
        return not row.is_missing and os.path.isfile(row.path)

    def _play_recording(self, row) -> None:
        self._open_recording(row, play_file)

    def _open_recording(self, row, open_path: Callable[[str], None]) -> None:
        if not self._is_available(row):
            self._set_status(f"File is missing: {row.path}", is_error=True)
            return
        try:
            open_path(row.path)
        except OSError as open_error:
            messagebox.showerror("Could not open the recording", str(open_error))

    def _show_recording_menu(self, event) -> None:
        tree = self.recordings_table.tree
        item = tree.identify_row(event.y)
        if not item:
            return
        tree.selection_set(item)
        row = self.recordings_table.row_at(item)
        state = "normal" if self._is_available(row) else "disabled"
        for index, open_path in enumerate((play_file, show_file_in_folder)):
            self.recording_menu.entryconfigure(
                index, state=state,
                command=lambda open_path=open_path: self._open_recording(row, open_path),
            )
        self.recording_menu.tk_popup(event.x_root, event.y_root)

    # -------------------------
    # Transcripts
    # -------------------------

    def _update_transcribe_button(self) -> None:
        is_running = self._speech_job is not None
        self.transcribe_button.configure(text="Stop" if is_running else "Transcribe")
        can_use = is_running or self.details is not None
        self.transcribe_button.state(["!disabled" if can_use else "disabled"])
        self.words_button.state(["!disabled" if self.details is not None else "disabled"])
        if self._words_dialog is not None and self._words_dialog.winfo_exists():
            self._words_dialog.update_buttons()

    def _show_transcription_status(self, text: str, is_error: bool = False) -> None:
        self.transcription_label.configure(
            text=text, foreground=self.palette.error if is_error else self.palette.text
        )
        self.transcription_label.pack(fill="x", padx=(8, 0), pady=(4, 0), before=self.title_label)

    def _toggle_transcription(self) -> None:
        if self._speech_job is not None:
            self._speech_job.cancel()
            self.transcribe_button.state(["disabled"])
            return
        if self.details is not None:
            self.start_transcription(self.details)

    def open_words_dialog(self) -> None:
        if self._words_dialog is not None and self._words_dialog.winfo_exists():
            self._words_dialog.lift()
        elif self.details is not None:
            try:
                self._words_dialog = WordsDialog(self, self.details)
            except (sqlite3.Error, RuntimeError) as store_error:
                messagebox.showerror("Could not read the words", str(store_error))

    def start_transcription(self, details: SubjectDetails, redo: bool = False) -> None:
        """
        Transcribe what is new, or redo what was made with another word list.

        Because redone transcripts carry the current list, a stopped redo
        continues where it left off.
        """
        needs_download = not SpeechFiles(self.database_path).are_installed()
        if needs_download and not self._confirm_download():
            return

        job = self._speech_job = SpeechJob(self.database_path)
        self._new_transcripts = {}
        subject, filters = details.subject, self.filters
        name = details.name or subject.label
        failed_clips = 0
        self._update_transcribe_button()
        self._show_transcription_status("Starting...")

        def work() -> tuple[int, int]:
            nonlocal failed_clips
            if needs_download:
                job.install(
                    lambda status: self._send_to_window(self._show_transcription_status, status)
                )
            words = load_word_list(self.database_path, subject.system)
            connection = open_index_for_reading(self.database_path)
            try:
                if redo:
                    clips = queries.load_outdated(
                        connection, subject, filters, build_word_list_id(words)
                    )
                else:
                    clips = queries.load_untranscribed(connection, subject, filters)
            finally:
                connection.close()
            if not clips:
                return 0, 0
            self._send_to_window(
                self._show_transcription_status, f"{name}: loading the speech model..."
            )
            started, note, done = 0.0, "", 0

            def on_ready(device: str) -> None:
                nonlocal started, note
                started = time.monotonic()
                note = "" if device == "cuda" else " (slow without an NVIDIA card)"

            def on_result(clip: Clip, transcript: Optional[Transcript]) -> None:
                nonlocal done, failed_clips
                done += 1
                failed_clips += transcript is None
                remaining = (time.monotonic() - started) / done * (len(clips) - done)
                status = (
                    f"{name}: {done:,} of {len(clips):,},"
                    f" {format_remaining(remaining)}{note}"
                )
                self._send_to_window(self._show_transcript, (clip, transcript, status))

            job.transcribe(clips, words, on_ready, on_result)
            return len(clips), failed_clips

        def on_done(result: tuple[int, int]) -> None:
            total, failed = result
            if not total:
                self._finish_transcription(
                    f"{name}: every transcript already uses the current words." if redo
                    else f"{name}: nothing left to transcribe."
                )
                return
            text = f"{name}: {total - failed:,} recordings transcribed."
            if failed:
                text += f" {failed:,} could not be read."
            self._finish_transcription(text)

        def on_error(error: Exception) -> None:
            if isinstance(error, TranscriptionCancelled):
                self._finish_transcription(
                    f"{name}: stopped. {len(self._new_transcripts):,} recordings transcribed."
                )
            else:
                self._finish_transcription(f"{name}: {error}", is_error=True)

        self._speech_thread = self.run_in_background(work, on_done, on_error)

    def _confirm_download(self) -> bool:
        size = "4 GB" if has_nvidia_card() else "2 GB"
        return messagebox.askyesno(
            "Set up transcribing",
            "Transcribing needs a speech model and its software. They are downloaded once"
            f" and take about {size} of disk space.\n\n"
            "After that everything runs on this computer. Your recordings are never"
            " uploaded.\n\nDownload now?",
            parent=self,
        )

    def _show_transcript(self, result: tuple[Clip, Optional[Transcript], str]) -> None:
        clip, transcript, status = result
        self._show_transcription_status(status)
        if transcript is None:
            return
        self._new_transcripts[clip.recording_id] = transcript
        table = self.recordings_table
        for index, row in enumerate(table.rows):
            if row.recording_id == clip.recording_id:
                table.replace_row(index, self._add_new_transcripts([row])[0])
                if table.tree.selection() == (str(index),):
                    self._show_full_transcript()
                return

    def _add_new_transcripts(self, rows: list) -> list:
        """Add results that were not saved yet when these rows were loaded."""
        return [
            row._replace(transcript=new.text, is_doubtful=new.is_doubtful)
            if (new := self._new_transcripts.get(row.recording_id)) else row
            for row in rows
        ]

    def _finish_transcription(self, text: str, is_error: bool = False) -> None:
        self._speech_job = None
        self._show_transcription_status(text, is_error)
        self._update_transcribe_button()
        if self.filters.said:  # There may be new matches.
            self._load_list()
            if self.subject is not None:
                self._load_details()

    def _show_full_transcript(self) -> None:
        rows = self.recordings_table.selected_rows()
        self.transcript_text.configure(state="normal")
        self.transcript_text.delete("1.0", "end")
        self.transcript_text.insert("1.0", format_transcript(rows[0]) if rows else "")
        self.transcript_text.configure(state="disabled")

    # -------------------------
    # Export
    # -------------------------

    def _update_export_button(self) -> None:
        is_activity_tab = self.details_tabs.index("current") == 0
        can_export = self.details is not None and not is_activity_tab
        self.details_export_button.state(["!disabled" if can_export else "disabled"])

    def _export_details_table(self) -> None:
        details = self.details
        if details is None:
            return
        if self.details_tabs.index("current") == 1:
            is_talkgroup = details.subject.kind == "talkgroup"
            self._export_table(
                self.related_tables[details.subject.kind],
                "radios_heard" if is_talkgroup else "talkgroups_heard",
            )
            return

        # Every matching recording, not only the pages loaded so far.
        subject, filters = details.subject, self.filters
        path = self._ask_export_path("recordings")
        if not path:
            return
        self._set_status("Exporting recordings...")

        def export() -> int:
            connection = open_index_for_reading(self.database_path)
            try:
                return write_table_csv(
                    path,
                    ["Started", "Seconds", "TGID or frequency", "Channel", "Radios",
                     "File", "Missing", "Transcript", "Doubtful"],
                    (
                        (row.started_at, row.duration, row.talkgroup, row.channel,
                         row.radios, row.path, int(row.is_missing), row.transcript,
                         int(row.is_doubtful))
                        for row in queries.iter_all_recordings(connection, subject, filters)
                    ),
                )
            finally:
                connection.close()

        self.run_in_background(
            export,
            lambda count: self._set_status(f"Exported {count:,} recordings to {path}"),
            self._show_export_error,
        )

    def _export_table(self, table: Table, name: str) -> None:
        path = self._ask_export_path(name)
        if not path:
            return
        try:
            count = write_table_csv(
                path,
                [column.title for column in table.columns],
                ([export_value(column, row) for column in table.columns] for row in table.rows),
            )
        except OSError as export_error:
            self._show_export_error(export_error)
            return
        self._set_status(f"Exported {count:,} rows to {path}")

    def _show_export_error(self, error: Exception) -> None:
        self._set_status("Export failed", is_error=True)
        messagebox.showerror("Export failed", str(error))

    def _ask_export_path(self, name: str) -> str:
        return filedialog.asksaveasfilename(
            title="Export CSV", defaultextension=".csv", initialfile=f"{name}.csv",
            filetypes=[("CSV Files", "*.csv"), ("All Files", "*.*")],
        )

    def close(self) -> None:
        """Stop the background threads. Call before destroying the window."""
        self._is_closed = True
        self.after_cancel(self._poll_job)
        if self._speech_job is not None:
            self._speech_job.cancel()
            self._speech_thread.join(timeout=5)
        self._list_worker.close()
        self._details_worker.close()


def export_value(column: Column, row: Any) -> Any:
    """Export numbers as plain numbers, so spreadsheets can use them."""
    value = column.sort_key(row)
    return value if isinstance(value, (int, float)) else column.text(row)


def write_table_csv(path: str, headers: list[str], rows) -> int:
    count = 0
    with open(path, "w", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file)
        writer.writerow(headers)
        for row in rows:
            writer.writerow(row)
            count += 1
    return count


# ------------------------------------------------------------
# Word list
# ------------------------------------------------------------

class WordsDialog(tk.Toplevel):
    """Edits the words the speech model should expect on one system."""

    def __init__(self, explorer: ExplorerPanel, details: SubjectDetails):
        self.explorer = explorer
        self.details = details
        system = details.subject.system
        words = load_word_list(explorer.database_path, system)

        super().__init__(explorer, background=explorer.palette.background)
        self.title(f"Words for {system or 'recordings without a system'}")
        self.geometry("620x360")
        self.minsize(520, 300)
        self.transient(explorer.winfo_toplevel())

        explorer._label(
            self,
            "Names, places and jargon that are said on this system, separated by commas."
            " The speech model then prefers them over words that sound alike. Example:"
            " cereal, dock door, air handler",
            wraplength=590, justify="left",
        ).pack(fill="x", padx=12, pady=(12, 6))

        # Packed from the bottom first, so small windows shrink the text box.
        actions = ttk.Frame(self, style="Explorer.TFrame")
        actions.pack(side="bottom", fill="x", padx=12, pady=(6, 12))
        explorer._button(actions, "Cancel", self.destroy).pack(side="right", padx=(6, 0))
        explorer._button(actions, "Save", self.save).pack(side="right", padx=(6, 0))
        self.redo_button = explorer._button(actions, "Save and redo", self.save_and_redo)
        self.redo_button.pack(side="right")
        name = details.name or details.subject.label
        explorer._label(
            self,
            "Save uses the words for new transcripts on every talkgroup of this system."
            f" Save and redo also replaces transcripts of {name} that were made with"
            " other words, within the current filters.",
            wraplength=590, justify="left",
        ).pack(side="bottom", fill="x", padx=12)
        self.error_label = explorer._label(
            self, wraplength=590, justify="left", foreground=explorer.palette.error
        )
        self.error_label.pack(side="bottom", fill="x", padx=12)

        self.words_text = tk.Text(
            self, height=5, wrap="word", undo=True, font="TkDefaultFont", padx=6, pady=4,
            relief="flat", highlightthickness=1, background=explorer.palette.field,
            foreground=explorer.palette.text, insertbackground=explorer.palette.text,
            highlightbackground=explorer.palette.border,
            highlightcolor=explorer.palette.accent,
        )
        self.words_text.insert("1.0", words)
        self.words_text.pack(fill="both", expand=True, padx=12, pady=(0, 6))
        self.words_text.focus_set()
        self.bind("<Escape>", lambda _event: self.destroy())
        self.update_buttons()

    def update_buttons(self) -> None:
        is_running = self.explorer._speech_job is not None
        self.redo_button.state(["disabled" if is_running else "!disabled"])

    def save(self) -> bool:
        """Save and close. Returns False if the words cannot be used."""
        try:
            words = clean_word_list(self.words_text.get("1.0", "end"))
            save_word_list(self.explorer.database_path, self.details.subject.system, words)
        except (ValueError, sqlite3.Error, RuntimeError) as save_error:
            self.error_label.configure(text=str(save_error))
            return False
        self.destroy()
        return True

    def save_and_redo(self) -> None:
        if self.save():
            self.explorer.start_transcription(self.details, redo=True)
