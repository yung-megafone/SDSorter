import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import sdsorter
import sdsorter_index as index
from sdsorter_index import Radio
from tests.wav_builder import write_wav

FIXTURES_ENVIRONMENT_VARIABLE = "SDSORTER_FIXTURES"


class TemporaryFolderTestCase(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(os.path.realpath(temporary_directory.name))
        self.audio = self.root / "audio"
        self.audio.mkdir()
        self.database = self.root / "data" / "index.db"

    def scan(self, folder=None, **options):
        return index.scan_folder(self.database, str(folder or self.audio), **options)

    def query(self, sql):
        connection = sqlite3.connect(self.database)
        try:
            return connection.execute(sql).fetchall()
        finally:
            connection.close()

    def totals(self):
        return self.query(
            "SELECT (SELECT COUNT(*) FROM recordings), (SELECT COUNT(*) FROM files),"
            " (SELECT COUNT(*) FROM files WHERE missing)"
        )[0]


class MetadataTests(TemporaryFolderTestCase):
    def read(self, **fields):
        path = write_wav(self.audio, "2025-03-01_10-20-30.wav", **fields)
        return index.read_recording_metadata(str(path))

    def test_basic_fields(self):
        metadata = self.read(seconds=2)
        self.assertEqual(
            ("County", "Police", "Dispatch", "100", 852237500, "Main Site", 2.0),
            (metadata.system, metadata.department, metadata.channel, metadata.tgid,
             metadata.frequency_hz, metadata.site, metadata.duration),
        )

    def test_hex_ids_become_decimal(self):
        metadata = self.read(tgid="TGID:2328h", unit="UID:1D0F02h", unit2="UID:10h")
        self.assertEqual("9000", metadata.tgid)
        self.assertEqual([Radio("1904386"), Radio("16")], metadata.radios)

    def test_tgid_stays_text(self):
        self.assertEqual("02-063", self.read(tgid="TGID:02-063").tgid)

    def test_tgid_fallbacks(self):
        self.assertEqual("77", self.read(tgid="", channel_id="77").tgid)
        self.assertEqual(
            "9000", self.read(tgid="", channel_id="ALL", comment="TGID:2328h").tgid
        )

    def test_conventional_has_no_tgid(self):
        metadata = self.read(
            system_type="Conventional", tgid="", channel_id="155692500",
            frequency="00000000",
        )
        self.assertEqual(("", 155692500), (metadata.tgid, metadata.frequency_hz))

    def test_quick_search_with_garbled_system_block(self):
        metadata = self.read(
            system_type="@", channel="152.945000MHz", tgid="", channel_id="ALL",
            frequency="00000000",
        )
        self.assertEqual(
            ("", "", 152945000),
            (metadata.system_type, metadata.tgid, metadata.frequency_hz),
        )

    def test_data_size_past_end_of_file(self):
        self.assertEqual(1.0, self.read(declared_data_size=10**9).duration)

    def test_not_a_wav(self):
        path = self.audio / "x.wav"
        path.write_bytes(b"\0" * 100)
        with self.assertRaises(ValueError):
            index.read_recording_metadata(str(path))

    def test_radio_combinations(self):
        for info_text, unid_text, binary_uid, expected in (
            ("UID:5", "UID:5", 5, {Radio("5")}),
            ("UID:5", "UID:6", 6, {Radio("5"), Radio("6")}),
            ("UID:0", "", 0, set()),
            ("UID:", "UID:0h", 0, set()),
            ("Car", "Car", 7, {Radio("7", name="Car")}),
            ("Car", "", 7, {Radio("7", name="Car")}),
            ("", "Car", 7, {Radio("7", name="Car")}),
            ("Car", "", 0, {Radio("Car", True)}),
            ("Car", "UID:7", 7, {Radio("Car", True), Radio("7")}),
            ("UID:5", "Car", 7, {Radio("5"), Radio("7", name="Car")}),
            # Here the number is the other radio's, so it says nothing about Car.
            ("UID:5", "Car", 5, {Radio("5"), Radio("Car", True)}),
            ("Car", "Base", 7, {Radio("Car", True), Radio("7", name="Base")}),
        ):
            with self.subTest(info=info_text, unid=unid_text, binary=binary_uid):
                self.assertEqual(
                    expected, set(index.combine_radios(info_text, unid_text, binary_uid))
                )


class ScanTests(TemporaryFolderTestCase):
    def add(self, count=5, folder="a"):
        for number in range(count):
            write_wav(
                self.audio / folder, f"2025-03-01_10-20-{number:02d}.wav",
                unit=f"UID:{number + 1}",
            )

    def test_rescan_and_copied_folder_add_no_recordings(self):
        self.add()
        self.assertEqual(5, self.scan().new_recordings)
        again = self.scan()
        self.assertEqual((0, 5), (again.new_recordings, again.unchanged_files))
        shutil.copytree(self.audio / "a", self.audio / "b")
        self.assertEqual(0, self.scan().new_recordings)
        self.assertEqual((5, 10, 0), self.totals())

    def test_renamed_collision_is_the_same_recording(self):
        self.add(1)
        shutil.copy(
            self.audio / "a" / "2025-03-01_10-20-00.wav",
            self.audio / "2025-03-01_10-20-00_1.wav",
        )
        self.scan()
        self.assertEqual((1, 2, 0), self.totals())

    def test_cancel_then_rescan_matches_a_full_scan(self):
        self.add(40)
        cancel_event = threading.Event()
        real_store = index.store_recording
        stored = []

        def cancel_after_15(*arguments):
            stored.append(real_store(*arguments))
            if len(stored) == 15:
                cancel_event.set()
            return stored[-1]

        with mock.patch.object(index, "store_recording", cancel_after_15):
            self.assertTrue(self.scan(cancel_event=cancel_event).was_cancelled)
        self.assertEqual((15, 15, 0), self.totals())
        self.scan()
        self.assertEqual((40, 40, 0), self.totals())

    def test_missing_files_keep_history_and_can_return(self):
        self.add()
        self.scan()
        moved = self.root / "moved.wav"
        original = self.audio / "a" / "2025-03-01_10-20-00.wav"
        original.rename(moved)
        self.assertEqual(1, self.scan().newly_missing_files)
        self.assertEqual((5, 5, 1), self.totals())
        moved.rename(original)
        self.scan()
        self.assertEqual((5, 5, 0), self.totals())

    def test_only_the_scanned_folder_is_marked(self):
        self.add(2, "a")
        self.add(3, "a2")  # Shares the prefix "a".
        self.scan()
        shutil.rmtree(self.audio / "a2")
        (self.audio / "a" / "2025-03-01_10-20-00.wav").unlink()
        self.scan(self.audio / "a")
        self.assertEqual(1, self.totals()[2])

    def test_unplugged_card_marks_nothing(self):
        self.add()
        self.scan()
        shutil.rmtree(self.audio)
        with self.assertRaises(FileNotFoundError):
            self.scan()
        self.audio.mkdir()  # An empty mount point.
        self.scan()
        self.assertEqual((5, 5, 0), self.totals())

    def test_cancelled_or_incomplete_scan_marks_nothing(self):
        self.add(2, "a")
        self.add(2, "b")
        self.scan()
        (self.audio / "a" / "2025-03-01_10-20-00.wav").unlink()
        cancel_event = threading.Event()
        cancel_event.set()
        self.scan(cancel_event=cancel_event)
        real_scandir = os.scandir

        def failing_scandir(path):
            if str(path).endswith("b"):
                raise PermissionError("denied")
            return real_scandir(path)

        with mock.patch.object(index.os, "scandir", failing_scandir):
            self.scan()
        self.assertEqual(0, self.totals()[2])

    def test_completed_partial_copy_replaces_the_partial(self):
        name = "2025-03-01_10-20-30.wav"
        path = write_wav(self.audio, name)
        complete = path.read_bytes()
        path.write_bytes(complete[:-500])
        self.scan()
        path.write_bytes(complete)
        self.scan()
        self.assertEqual((1, 1, 0), self.totals())

    def test_skipped_files_keep_their_reason(self):
        self.add(1)
        (self.audio / "2025-03-01_00-00-00.wav").write_bytes(b"\0" * 50)
        write_wav(self.audio, "no-date.wav")
        for _ in range(2):
            self.assertEqual(2, len(self.scan().skipped_files))
        reasons = {reason for _, reason in self.query("SELECT * FROM skipped_files")}
        self.assertEqual({"Not a WAV file", "No start time in the filename"}, reasons)

    def test_scanning_never_changes_recordings(self):
        self.add()
        paths = sorted(self.audio.rglob("*.wav"))
        before = [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths]
        self.scan()
        self.assertEqual(before, [(p.read_bytes(), p.stat().st_mtime_ns) for p in paths])

    def test_version_2_index_is_upgraded(self):
        self.database.parent.mkdir()
        connection = sqlite3.connect(self.database)
        connection.executescript(index.SCHEMA_SQL + index.NAME_RULES_SCHEMA_SQL)
        connection.executemany(
            "INSERT INTO recordings (content_key, started_at, day, hour, weekday, system,"
            " system_type, tgid, frequency_hz) VALUES (?, '', '', 0, 0, '', ?, ?, 5)",
            [("a", "P25Standard", "1"), ("b", "DmrOneFrequency", "1"), ("c", "", "")],
        )
        connection.execute("PRAGMA user_version = 2")
        connection.commit()
        connection.close()
        self.assertTrue(index.needs_preparation(self.database))
        index.open_index(self.database).close()
        self.assertFalse(index.needs_preparation(self.database))
        self.assertEqual(
            [(None,), (5,), (5,)],
            self.query("SELECT channel_hz FROM recordings ORDER BY content_key"),
        )

    def test_newer_schema_is_refused(self):
        index.open_index(self.database).close()
        connection = sqlite3.connect(self.database)
        connection.execute("PRAGMA user_version = 99")
        connection.close()
        with self.assertRaises(RuntimeError):
            index.open_index(self.database)


class AnalysisTests(TemporaryFolderTestCase):
    def test_analysis_and_export_use_only_the_chosen_folder(self):
        write_wav(self.audio / "one", "2025-03-01_10-20-30.wav", tgid="TGID:2328h")
        write_wav(self.audio / "one" / "copy", "2025-03-01_10-20-30.wav", tgid="TGID:2328h")
        write_wav(self.audio / "one", "2026-03-01_11-00-00.wav", tgid="TGID:9000",
                  unit="Car", unit2="Car", binary_uid=7)
        write_wav(self.audio / "two", "2025-03-01_10-20-31.wav", tgid="TGID:5")
        self.scan()
        results = sdsorter.run_analysis_operation(
            str(self.audio / "one"), index_database_path=self.database
        )
        self.assertEqual(3, results.total_wav_files_found)
        self.assertEqual(2, results.unique_recordings)
        self.assertEqual({"9000 Dispatch [County]": 2}, dict(results.talkgroup_counts))
        self.assertEqual(
            {("County", "1", "", 1), ("County", "7", "Car", 1)}, set(results.radio_rows)
        )
        self.assertEqual(2, sum(results.daily_activity_counts.values()))
        self.assertEqual({10: 1, 11: 1}, dict(results.hourly_activity_counts))

        written = sdsorter.export_analysis_results_to_csv_files(
            results, str(self.root / "export")
        )
        self.assertTrue(all(os.path.isfile(path) for path in written))
        self.assertIn(
            "County,9000,Dispatch,2",
            (self.root / "export" / "talkgroups.csv").read_text(),
        )


class StorageTests(TemporaryFolderTestCase):
    def storage(self, frozen, files=(), writable=True):
        program = self.root / "program"
        program.mkdir(exist_ok=True)
        for name in files:
            (program / name).touch()
        sdsorter.get_application_storage_directory.cache_clear()
        self.addCleanup(sdsorter.get_application_storage_directory.cache_clear)
        environment = {"XDG_DATA_HOME": str(self.root), "LOCALAPPDATA": str(self.root)}
        blocked = None if writable else PermissionError("denied")
        with mock.patch.dict(os.environ, environment), mock.patch.object(
            sys, "frozen", frozen, create=True
        ), mock.patch.object(
            sdsorter, "get_program_directory", return_value=program
        ), mock.patch.object(
            sdsorter.tempfile, "TemporaryFile", side_effect=blocked
        ) as probe:
            probe.return_value = mock.MagicMock()
            os.environ.pop(sdsorter.DATA_DIRECTORY_ENVIRONMENT_VARIABLE, None)
            return sdsorter.get_application_storage_directory().name

    def test_storage_location(self):
        if sys.platform == "darwin":
            self.skipTest("macOS uses the home folder")
        self.assertEqual("SDSorter", self.storage(frozen=False))
        self.assertEqual("program", self.storage(frozen=True))
        self.assertEqual("SDSorter", self.storage(frozen=True, writable=False))
        self.assertEqual("SDSorter", self.storage(frozen=True, files=["unins000.exe"]))

    def test_old_settings_are_imported_once(self):
        program, data = self.root / "program", self.root / "data"
        program.mkdir()
        data.mkdir()
        name = sdsorter.APPLICATION_SETTINGS_FILENAME
        (program / name).write_text(json.dumps({"from": "old"}))
        with mock.patch.object(
            sdsorter, "get_program_directory", return_value=program
        ), mock.patch.object(
            sdsorter, "get_application_storage_directory", return_value=data
        ):
            self.assertEqual({"from": "old"}, sdsorter.load_application_settings())
            sdsorter.save_application_settings({"from": "new"})
            self.assertEqual({"from": "new"}, sdsorter.load_application_settings())
        self.assertEqual({"from": "old"}, json.loads((program / name).read_text()))


@unittest.skipUnless(
    os.environ.get(FIXTURES_ENVIRONMENT_VARIABLE),
    f"Set {FIXTURES_ENVIRONMENT_VARIABLE} to Bearcatter's wavparse/fixtures folder",
)
class RealFixtureTests(TemporaryFolderTestCase):
    def test_expected_totals(self):
        results = self.scan(os.environ[FIXTURES_ENVIRONMENT_VARIABLE])
        self.assertEqual((944, []), (results.files_found, results.skipped_files))
        with_tgid = (
            "FROM recordings JOIN recording_radios ON recording_id = id WHERE tgid != ''"
        )
        for expected, sql in (
            (931, "SELECT COUNT(*) FROM recordings WHERE tgid != ''"),
            (44, "SELECT COUNT(*) FROM (SELECT DISTINCT system, tgid FROM recordings"
                 " WHERE tgid != '')"),
            (175, f"SELECT COUNT(*) FROM (SELECT DISTINCT system, radio {with_tgid})"),
            (13, f"SELECT COUNT(*) FROM (SELECT 1 {with_tgid} GROUP BY system, radio"
                 " HAVING COUNT(DISTINCT tgid) > 1)"),
            (8, f"SELECT COUNT(DISTINCT tgid) {with_tgid} AND radio = '16103'"),
            (11, f"SELECT COUNT(*) {with_tgid} AND radio = '16103'"),
            (235, "SELECT COUNT(*) FROM recordings WHERE tgid = '10961'"),
        ):
            with self.subTest(sql=sql):
                self.assertEqual(expected, self.query(sql)[0][0])


if __name__ == "__main__":
    unittest.main()
