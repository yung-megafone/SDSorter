"""Collision, dry run and heatmap tests. Run with: python -m unittest"""

import errno
import os
import tempfile
import unittest
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from unittest import mock

import sdsorter

NAME = "2025-03-01_10-20-30.wav"


class SortCollisionTests(unittest.TestCase):
    def setUp(self):
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        self.root = Path(temporary_directory.name)
        self.source = self.root / "source"
        self.destination = self.root / "sorted"
        self.day = self.destination / "2025" / "03" / "01"

    def add_source(self, folder, content, name=NAME):
        path = self.source / folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def sort(self, source=None, **options):
        self.log = []
        return sdsorter.run_sort_operation(
            sdsorter.SortOperationOptions(
                source or self.source, self.destination, **options
            ),
            log_callback=self.log.append,
        )

    def sorted_contents(self):
        return {p.name: p.read_bytes() for p in self.day.iterdir()}

    def assert_counts(self, results, processed, already_sorted, renamed, errors=0):
        self.assertEqual(
            (processed, already_sorted, renamed, errors),
            (
                results.processed_file_count,
                results.already_sorted_count,
                results.renamed_count,
                results.error_count,
            ),
        )

    def test_same_name_same_content(self):
        for move in (False, True):
            with self.subTest(move=move):
                sources = [self.add_source("a", b"one"), self.add_source("b", b"one")]
                results = self.sort(move_files_instead_of_copying=move)
                self.assert_counts(results, 2, 2 if move else 1, 0)
                self.assertEqual({NAME: b"one"}, self.sorted_contents())
                self.assertEqual([not move] * 2, [p.exists() for p in sources])

    def test_same_name_different_content(self):
        for move in (False, True):
            with self.subTest(move=move), tempfile.TemporaryDirectory() as folder:
                self.source = Path(folder) / "source"
                self.destination = Path(folder) / "sorted"
                self.day = self.destination / "2025" / "03" / "01"
                sources = [
                    self.add_source(name, content)
                    for name, content in (("a", b"one"), ("b", b"two"), ("c", b"six"))
                ]
                results = self.sort(move_files_instead_of_copying=move)
                self.assert_counts(results, 3, 0, 2)
                contents = self.sorted_contents()
                self.assertEqual(
                    {NAME, "2025-03-01_10-20-30_1.wav", "2025-03-01_10-20-30_2.wav"},
                    set(contents),
                )
                self.assertEqual({b"one", b"two", b"six"}, set(contents.values()))
                self.assertEqual([not move] * 3, [p.exists() for p in sources])

    def test_repeating_a_sort_adds_nothing(self):
        self.add_source("a", b"one")
        self.add_source("b", b"two")
        self.sort()
        self.assert_counts(self.sort(), 2, 2, 0)
        self.assertEqual(2, len(self.sorted_contents()))

    def test_sorting_a_sorted_folder_in_place_keeps_files(self):
        self.add_source("a", b"one")
        self.add_source("b", b"two")
        self.sort(move_files_instead_of_copying=True)
        results = self.sort(self.destination, move_files_instead_of_copying=True)
        self.assert_counts(results, 2, 2, 0)
        self.assertEqual({b"one", b"two"}, set(self.sorted_contents().values()))

    def test_dry_run_reports_counts_and_changes_nothing(self):
        for folder, content in (("a", b"one"), ("b", b"one"), ("c", b"two")):
            self.add_source(folder, content)
        results = self.sort(
            perform_dry_run_only=True, move_files_instead_of_copying=True
        )
        self.assert_counts(results, 3, 1, 1)
        self.assertFalse(self.destination.exists())
        self.assertEqual(3, len(list(self.source.rglob("*.wav"))))
        self.assertIn("would be renamed", results.describe_counts())

    def fake_other_filesystem(self):
        """Make source renames fail the way a different drive does."""
        real_rename, source = os.rename, str(self.source)

        def rename(old, new):
            if str(old).startswith(source):
                raise OSError(errno.EXDEV, "Invalid cross-device link")
            real_rename(old, new)

        return mock.patch.multiple(
            os, rename=rename, link=mock.Mock(side_effect=OSError(errno.EPERM, "no links"))
        )

    def test_move_across_filesystems(self):
        self.add_source("a", b"one")
        self.add_source("b", b"two")
        with self.fake_other_filesystem():
            results = self.sort(move_files_instead_of_copying=True)
        self.assert_counts(results, 2, 0, 1)
        self.assertEqual({b"one", b"two"}, set(self.sorted_contents().values()))
        self.assertEqual([], list(self.source.rglob("*.wav")))

    def test_source_kept_when_the_copy_is_damaged(self):
        source = self.add_source("a", b"one")

        def damaged_copy(_source, target):
            Path(target).write_bytes(b"bad")

        with self.fake_other_filesystem(), mock.patch.object(
            sdsorter.shutil, "copy2", damaged_copy
        ):
            results = self.sort(move_files_instead_of_copying=True)
        self.assertEqual(1, results.error_count)
        self.assertEqual(b"one", source.read_bytes())

    def test_failed_copy_leaves_nothing_behind(self):
        self.add_source("a", b"one")
        with mock.patch.object(sdsorter.shutil, "copy2", side_effect=OSError("full")):
            self.assertEqual(1, self.sort().error_count)
        self.assertEqual({}, self.sorted_contents())

    def test_suffixed_names_sort_and_parse(self):
        name = "2025-03-01_10-20-30_2.wav"
        self.add_source("a", b"one", name)
        self.assert_counts(self.sort(), 1, 0, 0)
        self.assertEqual({name: b"one"}, self.sorted_contents())
        self.assertEqual(
            datetime(2025, 3, 1, 10, 20, 30),
            sdsorter.extract_recording_datetime_from_filename(name),
        )


class HeatmapTests(unittest.TestCase):
    counts = Counter({date(2025, 3, 1): 100, date(2026, 3, 1): 5})

    def test_same_date_adds_up_across_years(self):
        matrix = sdsorter.build_daily_activity_heatmap_matrix(self.counts)
        self.assertEqual(105, matrix[2][0])

    def test_one_year(self):
        for year, expected in ((2025, 100), (2026, 5), (2024, 0)):
            matrix = sdsorter.build_daily_activity_heatmap_matrix(self.counts, year)
            self.assertEqual(expected, matrix[2][0])


class EmptyFolderFieldTests(unittest.TestCase):
    """An empty field must not mean the folder the program was started from."""

    def start(self, start_job, **fields):
        """Press a start button. Returns (error title or None, job was started)."""
        window = mock.MagicMock(sort_job_is_running=False, analysis_job_is_running=False)
        window.explorer_panel.is_applying_names = False
        for name, text in fields.items():
            getattr(window, name).get.return_value = text
        with mock.patch.object(sdsorter.messagebox, "showerror") as show_error, \
                mock.patch.object(sdsorter.threading, "Thread") as thread:
            start_job(window)
        title = show_error.call_args[0][0] if show_error.called else None
        return title, thread.called

    def test_sort_needs_both_folders(self):
        for source, destination, expected in (
            ("", "sorted", ("Invalid source", False)),
            (".", "", ("Invalid destination", False)),
            (".", '  ""  ', ("Invalid destination", False)),
            (".", "sorted", (None, True)),
        ):
            with self.subTest(source=source, destination=destination):
                self.assertEqual(expected, self.start(
                    sdsorter.SDSorterApplication.start_sort_job,
                    sort_source_directory_entry=source,
                    sort_destination_directory_entry=destination,
                ))

    def test_analysis_needs_a_folder(self):
        for folder, expected in (("", ("Invalid folder", False)), (".", (None, True))):
            with self.subTest(folder=folder):
                self.assertEqual(expected, self.start(
                    sdsorter.SDSorterApplication.start_analysis_job,
                    analysis_root_directory_entry=folder,
                ))


if __name__ == "__main__":
    unittest.main()
