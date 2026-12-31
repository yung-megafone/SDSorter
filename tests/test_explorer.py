import csv
import gc
import time
import tkinter as tk
import unittest
from unittest import mock

import sdsorter_explorer as explorer
from sdsorter_names import NameRule
from sdsorter_queries import Subject
from tests.test_index import TemporaryFolderTestCase
from tests.test_transcripts import use_fake_worker
from tests.wav_builder import write_wav

FIRE = Subject("talkgroup", "County", "100")
POLICE = Subject("talkgroup", "County", "200")
RADIO = Subject("radio", "County", "1")


class FormattingTests(unittest.TestCase):
    def test_durations(self):
        for seconds, expected in (
            (None, ""), (2.26, "2.3 s"), (59.99, "60.0 s"), (125, "2 min 05 s"),
            (3 * 3600 + 60, "3 h 01 min"),
        ):
            self.assertEqual(expected, explorer.format_duration(seconds))

    def test_average_airtime_per_day(self):
        for seconds, days, expected in (
            (116982, 47, "32 h 29 min of airtime, about 41 min per day heard"),
            (30, 4, "30.0 s of airtime, about 7.5 s per day heard"),
            (7500, 2, "2 h 05 min of airtime, about 1 h 02 min per day heard"),
        ):
            self.assertEqual(expected, explorer.describe_airtime(seconds, days))

    def test_identifiers_sort_by_value(self):
        subjects = [Subject("radio", "", text) for text in ("Car", "100", "9", "02-063")]
        ordered = sorted(subjects, key=explorer.identifier_sort_key)
        self.assertEqual(["9", "100", "02-063", "Car"], [s.identifier for s in ordered])


class ExplorerPanelTestCase(TemporaryFolderTestCase):
    use_dark_mode = False

    def setUp(self):
        super().setUp()
        try:
            self.window = tk.Tk()
        except tk.TclError as display_error:
            self.skipTest(f"No display: {display_error}")
        self.addCleanup(self.release_window)
        self.window.geometry("1200x700")
        for minute in range(3):
            write_wav(self.audio, f"2025-03-01_10-{minute:02d}-00.wav", channel="Fire")
        write_wav(self.audio, "2025-03-02_10-00-00.wav", channel="Police", tgid="TGID:200",
                  department="Law")
        self.scan()
        self.panel = explorer.ExplorerPanel(self.window, self.database, self.use_dark_mode)
        self.addCleanup(self.panel.close)
        self.panel.pack(fill="both", expand=True)
        self.panel.refresh()
        self.wait_for(lambda: len(self.panel.list_table.rows) == 2)

    def release_window(self):
        """Free Tk objects here, or a later query thread may collect them and stall."""
        self.window.destroy()
        self.window = self.panel = None
        gc.collect()

    def wait_for(self, condition):
        deadline = time.monotonic() + 5
        while not condition():
            self.assertLess(time.monotonic(), deadline, "The Explorer did not update in time")
            self.window.update()
            time.sleep(0.005)
        self.window.update()

    def open(self, subject):
        self.panel.open_subject(subject)
        self.wait_for_subject(subject)

    def wait_for_subject(self, subject):
        self.wait_for(lambda: self.panel.details and self.panel.details.subject == subject)


class ExplorerPanelTests(ExplorerPanelTestCase):
    def test_opening_linked_items_and_going_back(self):
        panel = self.panel
        self.open(FIRE)
        self.assertIn("Fire  100", panel.title_label.cget("text"))
        summary = panel.summary_label.cget("text")
        self.assertIn("3.0 s of airtime, about 3.0 s per day heard", summary)
        self.assertIn("Heard on 1 of 2 covered days", summary)
        self.assertIn("Not enough data yet", summary)
        self.assertIn("1 burst per active day", summary)
        related = panel.related_tables["talkgroup"]
        related.tree.selection_set("0")
        related._open_selected()
        self.wait_for_subject(RADIO)
        self.assertEqual([FIRE, POLICE], [
            row.subject for row in panel.related_tables["radio"].rows])
        self.open(POLICE)
        panel.back_button.invoke()
        self.wait_for_subject(RADIO)
        panel.back_button.invoke()
        self.wait_for_subject(FIRE)
        self.assertTrue(panel.back_button.instate(["disabled"]))
        panel.forward_button.invoke()
        self.wait_for_subject(RADIO)
        self.open(FIRE)  # Opening something new drops the forward history.
        self.assertTrue(panel.forward_button.instate(["disabled"]))

    def test_filters_and_reset(self):
        panel = self.panel
        self.open(RADIO)
        self.assertEqual(4, panel.details.recordings)
        panel.department_box.set("Law")
        panel.department_box.event_generate("<<ComboboxSelected>>")
        self.wait_for(lambda: panel.details.recordings == 1 and len(panel.list_table.rows) == 1)
        panel.reset_filters()
        self.wait_for(lambda: panel.details.recordings == 4 and len(panel.list_table.rows) == 2)
        panel.search_entry.insert(0, "fire")
        panel._apply_filters()
        self.wait_for(lambda: [r.subject for r in panel.list_table.rows] == [FIRE])

    def test_invalid_date_keeps_the_last_filters(self):
        self.panel.first_day_entry.insert(0, "03/01/2025")
        self.panel._apply_filters()
        self.assertEqual("", self.panel.filters.first_day)
        self.assertIn("Dates must look like", self.panel.status_label.cget("text"))

    def test_switching_lists_and_sorting(self):
        panel = self.panel
        panel.show_list("radio")
        self.wait_for(lambda: [r.subject for r in panel.list_table.rows] == [RADIO])
        # Four one-second recordings on two days.
        self.assertEqual(
            ("4", "4.0 s", "2.0 s"), panel.list_table.tree.item("0", "values")[2:5]
        )
        panel.show_list("talkgroup")
        self.wait_for(lambda: len(panel.list_table.rows) == 2)
        self.assertEqual(FIRE, panel.list_table.rows[0].subject)  # Most recordings first.
        panel.list_table.sort_by(0)
        self.assertEqual("Fire", panel.list_table.tree.item("0", "values")[0])
        panel.list_table.sort_by(0)
        self.assertEqual("Police", panel.list_table.tree.item("0", "values")[0])

    def test_recordings_load_in_pages(self):
        real_load = explorer.queries.load_recordings
        with mock.patch.object(
            explorer.queries, "load_recordings",
            lambda *arguments: real_load(*arguments, **({"limit": 2})),
        ):
            self.open(FIRE)
            self.assertEqual(2, len(self.panel.recordings_table.rows))
            self.panel.load_more_button.invoke()
            self.wait_for(lambda: len(self.panel.recordings_table.rows) == 3)
        self.assertTrue(self.panel.load_more_button.instate(["disabled"]))

    def test_missing_files_cannot_be_opened(self):
        self.open(POLICE)
        row = self.panel.recordings_table.rows[0]
        with mock.patch.object(explorer, "play_file") as play_file:
            self.panel._play_recording(row)
            play_file.assert_called_once_with(row.path)
            (self.audio / "2025-03-02_10-00-00.wav").unlink()
            self.panel._play_recording(row)
            self.panel._play_recording(row._replace(is_missing=True))
            play_file.assert_called_once()

    def test_exports(self):
        path = str(self.root / "export.csv")
        with mock.patch.object(self.panel, "_ask_export_path", return_value=path):
            self.panel.list_export_button.invoke()
            with open(path, newline="", encoding="utf-8") as handle:
                rows = list(csv.reader(handle))
            self.assertEqual(["Airtime", "Per day"], rows[0][4:6])
            self.assertEqual(["Fire", "100", "County", "3", "3.0", "3.0"], rows[1][:6])

            self.open(FIRE)
            self.panel.details_tabs.select(2)
            self.window.update()
            self.panel.details_export_button.invoke()
            self.wait_for(lambda: "Exported 3" in self.panel.status_label.cget("text"))


class TranscriptionPanelTests(ExplorerPanelTestCase):
    def setUp(self):
        super().setUp()
        use_fake_worker(self, self.root)

    def finish(self):
        self.wait_for(lambda: self.panel._speech_job is None)

    def test_transcripts_appear_and_can_be_searched(self):
        self.assertTrue(self.panel.transcribe_button.instate(["disabled"]))
        self.open(FIRE)
        self.panel.transcribe_button.invoke()
        self.assertEqual("Stop", self.panel.transcribe_button.cget("text"))
        self.finish()
        self.assertEqual("Transcribe", self.panel.transcribe_button.cget("text"))
        self.assertIn("3 recordings", self.panel.transcription_label.cget("text"))
        table = self.panel.recordings_table
        self.assertTrue(all("Air Handler" in table.tree.set(i, "2") for i in "012"))
        table.tree.selection_set("0")
        self.window.update()
        self.assertIn("Air Handler", self.panel.transcript_text.get("1.0", "end"))
        self.panel.said_entry.insert(0, "air handler")
        self.panel._apply_filters()
        self.wait_for(lambda: len(self.panel.list_table.rows) == 1)
        self.assertEqual(FIRE, self.panel.list_table.rows[0].subject)

    def test_words_and_redo(self):
        self.assertTrue(self.panel.words_button.instate(["disabled"]))
        self.open(FIRE)
        self.panel.transcribe_button.invoke()
        self.finish()
        self.panel.words_button.invoke()
        dialog = self.panel._words_dialog
        dialog.words_text.insert("1.0", "x" * 600)
        dialog.redo_button.invoke()
        self.assertIn("characters", dialog.error_label.cget("text"))
        self.assertIsNone(self.panel._speech_job)
        dialog.words_text.delete("1.0", "end")
        dialog.words_text.insert("1.0", "cereal")
        dialog.redo_button.invoke()
        self.assertFalse(dialog.winfo_exists())
        self.finish()
        tree = self.panel.recordings_table.tree
        self.assertEqual({"Cereal line."}, {tree.set(i, "2") for i in "012"})
        self.panel.words_button.invoke()
        self.assertEqual("cereal", self.panel._words_dialog.words_text.get("1.0", "end").strip())
        self.panel._words_dialog.redo_button.invoke()
        self.finish()
        self.assertIn("already", self.panel.transcription_label.cget("text"))

    def test_stopping(self):
        write_wav(self.audio, "2025-03-01_13-00-00.wav", channel="Fire")  # Takes long.
        self.scan()
        self.open(FIRE)
        self.panel.transcribe_button.invoke()
        self.wait_for(lambda: self.panel._speech_job._process is not None)
        self.panel.transcribe_button.invoke()
        self.finish()
        self.assertIn("stopped", self.panel.transcription_label.cget("text"))

    def test_nothing_is_downloaded_without_asking(self):
        self.open(FIRE)
        with mock.patch.object(explorer.SpeechFiles, "are_installed", lambda self: False), \
                mock.patch.object(explorer.messagebox, "askyesno", return_value=False) as ask:
            self.panel.transcribe_button.invoke()
        ask.assert_called_once()
        self.assertIsNone(self.panel._speech_job)

    def test_older_index_is_upgraded_when_opened(self):
        with mock.patch.object(explorer, "needs_preparation", side_effect=[True, False]):
            self.panel.refresh()
            self.assertTrue(self.panel._is_preparing)
            self.wait_for(lambda: not self.panel._is_preparing)
        self.wait_for(lambda: "2 talkgroups" in self.panel.status_label.cget("text"))


class NamesDialogTests(ExplorerPanelTestCase):
    def open_dialog(self):
        self.panel.open_names_dialog()
        dialog = self.panel._names_dialog
        self.wait_for(lambda: "suggestions" in dialog.status_label.cget("text"))
        return dialog

    def fill(self, dialog, pattern, replacement):
        dialog._fill_form(NameRule("system", pattern, replacement, True))

    def test_adding_a_rule_renames_the_system(self):
        self.open(FIRE)
        dialog = self.open_dialog()
        self.fill(dialog, "Cou(n)ty", r"State\1")
        self.assertIn("County  →  Staten", dialog.preview_label.cget("text"))
        dialog.apply_rule_button.invoke()
        dialog.save_button.invoke()
        self.wait_for(lambda: self.panel.list_table.rows
                      and self.panel.list_table.rows[0].subject.system == "Staten")
        self.assertFalse(dialog.winfo_exists())
        self.assertIsNone(self.panel.subject)

        dialog = self.open_dialog()
        dialog.rules_table.tree.selection_set("0")
        dialog.rule_buttons[0].invoke()
        dialog.save_button.invoke()
        self.wait_for(lambda: self.panel.list_table.rows
                      and self.panel.list_table.rows[0].subject.system == "County")

    def test_invalid_rule_is_refused(self):
        dialog = self.open_dialog()
        self.fill(dialog, "(", "x")
        self.assertIn("Invalid regular expression", dialog.preview_label.cget("text"))
        dialog.apply_rule_button.invoke()
        self.assertEqual([], dialog.rules)

    def test_saving_waits_for_a_running_scan(self):
        dialog = self.open_dialog()
        self.panel.is_index_busy = lambda: True
        with mock.patch("sdsorter_names_dialog.messagebox.showinfo") as showinfo:
            dialog.save_button.invoke()
        showinfo.assert_called_once()
        self.assertTrue(dialog.winfo_exists())


class DarkExplorerPanelTests(ExplorerPanelTests):
    use_dark_mode = True


if __name__ == "__main__":
    unittest.main()
