"""
Transcripts: where they are kept, and the job that makes them.

Speech is recognized on this computer by sdsorter_transcribe_worker.py. It runs
as a separate process with its own Python packages, so the app itself stays
small and keeps running if the speech model fails. Recordings are only read.
This module has no GUI imports.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, NamedTuple, Optional

TRANSCRIPTS_FILENAME = "sdsorter_transcripts.db"
STORE_VERSION = 2
MINIMUM_SECONDS = 1.0  # Whisper mostly invents text for shorter recordings.

# Below this confidence, a second speech model rarely heard the same words.
DOUBTFUL_CONFIDENCE = -0.6
# Whisper writes these when it hears noise. People do say them too.
STOCK_PHRASES = {
    "you", "thank you", "thanks", "thank you very much", "thank you so much",
    "thanks for watching", "thank you for watching", "bye", "bye bye",
}

# Whisper reads at most 223 tokens of hints and drops the first ones beyond that.
MAXIMUM_WORD_LIST_LENGTH = 500
# Put before a word list. On test recordings this worked better than the list alone.
RADIO_PHRASES = "Two-way radio. Do you copy? Go ahead. 10-4. Stand by."

MODEL_NAME = "whisper-large-v3-turbo"
PACKAGES = ["faster-whisper==1.2.1", "ctranslate2==4.9.5"]
NVIDIA_PACKAGES = ["nvidia-cublas-cu12==12.9.3.13", "nvidia-cudnn-cu12==9.29.0.40"]
WORKER_PATH = Path(__file__).with_name("sdsorter_transcribe_worker.py")

STORE_SCHEMA_SQL = """
CREATE TABLE transcripts (
  content_key TEXT PRIMARY KEY,    -- same as in the index
  text TEXT NOT NULL,              -- empty if no speech was found
  search_text TEXT NOT NULL,       -- see normalize_words()
  is_doubtful INTEGER NOT NULL,
  confidence REAL,                 -- average log probability, 0 is certain
  model TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

# Version 2 adds word lists. word_list_id tells which list a transcript was made
# with; see build_word_list_id().
WORD_LISTS_SCHEMA_SQL = """
ALTER TABLE transcripts ADD COLUMN word_list_id TEXT NOT NULL DEFAULT '';
CREATE TABLE word_lists (system TEXT PRIMARY KEY, words TEXT NOT NULL);
"""

STORE_UPGRADES = (STORE_SCHEMA_SQL, WORD_LISTS_SCHEMA_SQL)


# ------------------------------------------------------------
# Storage
# ------------------------------------------------------------

def normalize_words(text: str) -> str:
    """Return lower-case words separated by single spaces, without punctuation."""
    return " ".join(re.findall(r"\w+", re.sub(r"['’]", "", text.casefold())))


def is_doubtful(text: str, confidence: float) -> bool:
    return bool(text) and (
        confidence < DOUBTFUL_CONFIDENCE or normalize_words(text) in STOCK_PHRASES
    )


def find_transcript_store(database_path: Path) -> Path:
    return Path(database_path).with_name(TRANSCRIPTS_FILENAME)


def read_store_version(connection: sqlite3.Connection) -> int:
    return connection.execute("PRAGMA user_version").fetchone()[0]


def is_store_ready(database_path: Path) -> bool:
    """Tell whether the store exists and has the current layout."""
    store_path = find_transcript_store(database_path)
    if not store_path.exists():
        return False
    connection = sqlite3.connect(
        store_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30
    )
    try:
        return read_store_version(connection) == STORE_VERSION
    finally:
        connection.close()


def open_transcript_store(database_path: Path) -> sqlite3.Connection:
    """Open the transcripts for writing, creating the file when needed."""
    connection = sqlite3.connect(str(find_transcript_store(database_path)), timeout=30)
    try:
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = NORMAL")
        if read_store_version(connection) != STORE_VERSION:
            # Take the lock before looking again: another connection may be upgrading.
            connection.execute("BEGIN IMMEDIATE")
            version = read_store_version(connection)
            if version > STORE_VERSION:
                raise RuntimeError("The transcripts were made by a newer SDSorter.")
            for schema_sql in STORE_UPGRADES[version:]:
                for statement in schema_sql.split(";"):  # executescript() would commit.
                    connection.execute(statement)
            connection.execute(f"PRAGMA user_version = {STORE_VERSION}")
            connection.commit()
    except BaseException:
        connection.close()
        raise
    return connection


def create_transcript_store(database_path: Path) -> None:
    open_transcript_store(database_path).close()


def attach_transcripts(connection: sqlite3.Connection, database_path: Path) -> None:
    """Make "transcripts" readable next to the index. It is empty without a store."""
    store_path = find_transcript_store(database_path)
    if store_path.exists():
        connection.execute(
            "ATTACH ? AS transcript_store", (store_path.resolve().as_uri() + "?mode=ro",)
        )
    else:
        for schema_sql in STORE_UPGRADES:
            for statement in schema_sql.split(";"):
                connection.execute(statement.replace("CREATE TABLE", "CREATE TEMP TABLE"))


def read_transcript_version(connection: sqlite3.Connection) -> int:
    """Return a number that changes when another connection adds transcripts."""
    row = connection.execute("PRAGMA transcript_store.data_version").fetchone()
    return row[0] if row else 0


# ------------------------------------------------------------
# Word lists
# ------------------------------------------------------------

def clean_word_list(text: str) -> str:
    """Return the entries separated by ", ". Raises ValueError if there are too many."""
    entries: dict[str, str] = {}
    for entry in re.split(r"[,;\n]", text):
        entry = " ".join(entry.split())
        if entry:
            entries.setdefault(entry.casefold(), entry)
    words = ", ".join(entries.values())
    if len(words) > MAXIMUM_WORD_LIST_LENGTH:
        raise ValueError(
            f"The list has {len(words)} characters, but the speech model can only use"
            f" {MAXIMUM_WORD_LIST_LENGTH}. Keep the words it gets wrong most often."
        )
    return words


def build_word_list_id(words: str) -> str:
    return hashlib.blake2b(words.encode(), digest_size=8).hexdigest() if words else ""


def build_prompt(words: str) -> str:
    return f"{RADIO_PHRASES} {words}." if words else ""


def load_word_list(database_path: Path, system: str) -> str:
    connection = open_transcript_store(database_path)
    try:
        row = connection.execute(
            "SELECT words FROM word_lists WHERE system = ?", (system,)
        ).fetchone()
    finally:
        connection.close()
    return row[0] if row else ""


def save_word_list(database_path: Path, system: str, words: str) -> None:
    connection = open_transcript_store(database_path)
    try:
        connection.execute("INSERT OR REPLACE INTO word_lists VALUES (?, ?)", (system, words))
        connection.commit()
    finally:
        connection.close()


# ------------------------------------------------------------
# Transcripts
# ------------------------------------------------------------

class Clip(NamedTuple):
    recording_id: int
    content_key: str
    path: str


class Transcript(NamedTuple):
    text: str
    is_doubtful: bool


def store_transcript(
    connection: sqlite3.Connection, content_key: str, text: str, confidence: float,
    word_list_id: str,
) -> Transcript:
    transcript = Transcript(text, is_doubtful(text, confidence))
    connection.execute(
        "INSERT OR REPLACE INTO transcripts VALUES (?,?,?,?,?,?,?,?)",
        (
            content_key, text, f" {normalize_words(text)} ", int(transcript.is_doubtful),
            confidence, MODEL_NAME, datetime.now().isoformat(" ", "seconds"), word_list_id,
        ),
    )
    connection.commit()
    return transcript


# ------------------------------------------------------------
# Speech recognition
# ------------------------------------------------------------

class TranscriptionError(RuntimeError):
    """A problem the user can read about."""


class TranscriptionCancelled(Exception):
    pass


class SpeechFiles:
    """The downloaded packages and model, kept beside the index."""

    def __init__(self, database_path: Path):
        self.folder = Path(database_path).with_name("transcription")
        self.environment = self.folder / "venv"
        self.model = self.folder / MODEL_NAME
        self.log = self.folder / "transcription.log"
        self.ready_marker = self.folder / "ready.json"

    @property
    def python(self) -> Path:
        if sys.platform == "win32":
            return self.environment / "Scripts" / "python.exe"
        return self.environment / "bin" / "python"

    def are_installed(self) -> bool:
        try:
            installed = json.loads(self.ready_marker.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return installed == self.describe() and self.python.exists()

    @staticmethod
    def describe() -> dict:
        return {"packages": PACKAGES, "model": MODEL_NAME}

    def build_environment_variables(self) -> dict[str, str]:
        """Return variables that let the worker find the NVIDIA libraries."""
        variables = dict(os.environ)
        for name in ("PYTHONHOME", "PYTHONPATH"):  # These belong to the app's Python.
            variables.pop(name, None)
        is_windows = sys.platform == "win32"
        name = "PATH" if is_windows else "LD_LIBRARY_PATH"
        libraries = sorted(
            str(folder)
            for folder in self.environment.glob(
                "Lib/site-packages/nvidia/*/bin" if is_windows
                else "lib/python*/site-packages/nvidia/*/lib"
            )
        )
        variables[name] = os.pathsep.join(filter(None, [*libraries, variables.get(name)]))
        variables.update(PYTHONUTF8="1", HF_HUB_DISABLE_TELEMETRY="1")
        return variables


def has_nvidia_card() -> bool:
    return shutil.which("nvidia-smi") is not None


def find_system_python() -> str:
    """Return a Python that can create an environment."""
    if not getattr(sys, "frozen", False):
        return sys.executable
    for name in ("python3", "python", "py"):
        path = shutil.which(name)
        if path:
            return path
    raise TranscriptionError("Transcribing needs Python 3.11 or newer to be installed.")


class SpeechJob:
    """
    One installation or one run of the speech model.

    install() and transcribe() block, so call them on a background thread.
    cancel() may be called from any thread.
    """

    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.files = SpeechFiles(database_path)
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._is_cancelled = False

    def cancel(self) -> None:
        with self._lock:
            self._is_cancelled = True
            if self._process is not None:
                self._process.kill()  # Nothing is lost: each result is saved at once.

    def _start(self, command: list, log_file, **options) -> subprocess.Popen:
        with self._lock:
            if self._is_cancelled:
                raise TranscriptionCancelled
            self._process = subprocess.Popen(
                [str(part) for part in command], stderr=log_file,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options,
            )
            return self._process

    def _raise_for_exit(self, problem: str) -> None:
        if self._is_cancelled:
            raise TranscriptionCancelled
        raise TranscriptionError(f"{problem} Details are in {self.files.log}")

    # -------------------------
    # Installation
    # -------------------------

    def install(self, on_status: Callable[[str], None]) -> None:
        """Download the packages and the model. This is the only use of the internet."""
        files = self.files
        python = find_system_python()
        files.folder.mkdir(parents=True, exist_ok=True)
        files.ready_marker.unlink(missing_ok=True)
        # The usual temporary folder can be in memory, and too small for this.
        temporary_folder = files.folder / "tmp"
        temporary_folder.mkdir(exist_ok=True)
        packages = PACKAGES + (NVIDIA_PACKAGES if has_nvidia_card() else [])
        try:
            for status, command in (
                ("Preparing...", [python, "-m", "venv", "--clear", files.environment]),
                ("Downloading speech software (step 1 of 2)...",
                 [files.python, "-m", "pip", "install", "--no-cache-dir",
                  "--disable-pip-version-check", *packages]),
                ("Downloading the speech model (step 2 of 2)...",
                 [files.python, WORKER_PATH, "--download", files.model]),
            ):
                on_status(status)
                variables = files.build_environment_variables()
                variables.update(dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(temporary_folder)))
                with open(files.log, "ab") as log_file:
                    process = self._start(
                        command, log_file, stdin=subprocess.DEVNULL, stdout=log_file,
                        env=variables,
                    )
                    if process.wait() != 0:
                        self._raise_for_exit("The download failed.")
            files.ready_marker.write_text(json.dumps(files.describe()), encoding="utf-8")
        finally:
            shutil.rmtree(temporary_folder, ignore_errors=True)

    # -------------------------
    # Transcribing
    # -------------------------

    def transcribe(
        self,
        clips: list[Clip],
        words: str,
        on_ready: Callable[[str], None],
        on_result: Callable[[Clip, Optional[Transcript]], None],
    ) -> None:
        """
        Transcribe the clips in order, saving each result before the next one.
        words is a cleaned word list, or empty. A result replaces an earlier one.

        on_ready gets "cuda" or "cpu". on_result gets None for a clip that could
        not be read; it is tried again next time.
        """
        word_list_id, prompt = build_word_list_id(words), build_prompt(words)
        connection = open_transcript_store(self.database_path)
        process = None
        try:
            with open(self.files.log, "wb") as log_file:
                process = self._start(
                    [self.files.python, WORKER_PATH, self.files.model], log_file,
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8",
                    env={**self.files.build_environment_variables(), "HF_HUB_OFFLINE": "1"},
                )
            on_ready(self._read_reply(process)["device"])
            for clip in clips:
                try:
                    process.stdin.write(json.dumps({"path": clip.path, "prompt": prompt}) + "\n")
                    process.stdin.flush()
                except OSError:
                    self._raise_for_exit("The speech model stopped. Finished work is saved.")
                reply = self._read_reply(process)
                transcript = None
                if "text" in reply:
                    transcript = store_transcript(
                        connection, clip.content_key, reply["text"], reply["confidence"],
                        word_list_id,
                    )
                on_result(clip, transcript)
        finally:
            connection.close()
            if process is not None:
                process.kill()
                process.wait()
                process.stdout.close()
                try:
                    process.stdin.close()
                except OSError:
                    pass  # The worker had already stopped.

    def _read_reply(self, process: subprocess.Popen) -> dict:
        line = process.stdout.readline()
        if self._is_cancelled or not line.endswith("\n"):
            self._raise_for_exit("The speech model stopped. Finished work is saved.")
        reply = json.loads(line)
        if "fatal" in reply:
            raise TranscriptionError(reply["fatal"])
        return reply
