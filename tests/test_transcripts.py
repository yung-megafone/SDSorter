import importlib.util
import os
import sys
import threading
import unittest
import wave
from pathlib import Path
from unittest import mock

import sdsorter_index as index
import sdsorter_queries as queries
import sdsorter_transcribe_worker as worker
import sdsorter_transcripts as transcripts
from sdsorter_queries import Filters, Subject
from tests.test_index import TemporaryFolderTestCase
from tests.wav_builder import write_wav

FIRE = Subject("talkgroup", "County", "100")

# Answers like the real worker, without a speech model.
FAKE_WORKER = """
import json, os, sys, time
print(json.dumps({"device": "cpu"}), flush=True)
for line in sys.stdin:
    name = os.path.basename(json.loads(line))
    if "_11-" in name:
        print(json.dumps({"error": "unreadable"}), flush=True)
    elif "_12-" in name:
        sys.exit(1)
    elif "_13-" in name:
        time.sleep(60)
    elif "_14-" in name:
        print(json.dumps({"fatal": "Not enough free memory."}), flush=True)
    else:
        print(json.dumps({"text": "Air Handler One, don't stop.", "confidence": -0.2}),
              flush=True)
"""


def use_fake_worker(test, folder):
    """Make every SpeechJob run FAKE_WORKER with this Python."""
    path = Path(folder) / "fake_worker.py"
    path.write_text(FAKE_WORKER)
    for patch in (
        mock.patch.object(transcripts, "WORKER_PATH", path),
        mock.patch.object(transcripts.SpeechFiles, "python", Path(sys.executable)),
        mock.patch.object(transcripts.SpeechFiles, "are_installed", lambda self: True),
    ):
        patch.start()
        test.addCleanup(patch.stop)
    (Path(folder) / "data" / "transcription").mkdir(parents=True, exist_ok=True)


class TextTests(unittest.TestCase):
    def test_words_are_normalized(self):
        self.assertEqual("dont stop 10 4", transcripts.normalize_words("Don’t  STOP, 10-4!"))

    def test_doubtful_text(self):
        for text, confidence, expected in (
            ("Thank you.", -0.1, True), ("Dock door five", -0.9, True),
            ("Dock door five", -0.2, False), ("", -2, False),
        ):
            self.assertEqual(expected, transcripts.is_doubtful(text, confidence))


class TranscriptionTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        use_fake_worker(self, self.root)

    def record(self, *hours, **fields):
        for hour in hours:
            write_wav(self.audio, f"2025-03-01_{hour}-00-00.wav", **fields)
        self.scan()

    def read(self, function, *arguments):
        connection = index.open_index_for_reading(self.database)
        try:
            return function(connection, *arguments)
        finally:
            connection.close()

    def pending(self):
        return self.read(queries.load_untranscribed, FIRE, Filters())

    def transcribe(self, job=None, on_result=lambda clip, transcript: None):
        job = job or transcripts.SpeechJob(self.database)
        job.transcribe(self.pending(), lambda device: None, on_result)

    def test_finished_clips_are_not_repeated(self):
        self.record("08", "09")
        self.record("10", seconds=0.5)  # Too short.
        self.assertEqual(2, len(self.pending()))
        self.transcribe()
        self.assertEqual([], self.pending())
        rows = self.read(queries.load_recordings, FIRE, Filters())
        self.assertEqual(
            [None, "Air Handler One, don't stop.", "Air Handler One, don't stop."],
            [row.transcript for row in rows],
        )

    def test_unreadable_clip_does_not_stop_the_rest(self):
        self.record("08", "11")
        results = []
        self.transcribe(on_result=lambda clip, transcript: results.append(transcript))
        self.assertEqual([None, False], [r and r.is_doubtful for r in results])
        self.assertEqual(1, len(self.pending()))

    def test_worker_crash_keeps_finished_work(self):
        self.record("08", "12", "15")  # Newest first, so 08 is never reached.
        with self.assertRaisesRegex(transcripts.TranscriptionError, "stopped"):
            self.transcribe()
        self.assertEqual(2, len(self.pending()))

    def test_worker_can_explain_why_it_stops(self):
        self.record("14")
        with self.assertRaisesRegex(transcripts.TranscriptionError, "free memory"):
            self.transcribe()

    def test_cancel_interrupts_a_long_clip(self):
        self.record("13", "15")
        job = transcripts.SpeechJob(self.database)
        with self.assertRaises(transcripts.TranscriptionCancelled):
            self.transcribe(job, lambda clip, _: threading.Timer(0.1, job.cancel).start())
        self.assertEqual(1, len(self.pending()))
        with self.assertRaises(transcripts.TranscriptionCancelled):
            self.transcribe(job)  # A cancelled job never starts again.

    def test_missing_files_are_left_out(self):
        self.record("08", "09")
        os.remove(self.audio / "2025-03-01_08-00-00.wav")
        self.scan()
        self.assertEqual(1, len(self.pending()))

    def test_said_filter(self):
        self.record("08")
        self.transcribe()
        self.record("09")
        cache = queries.ListCache()
        for said, expected in (
            ("air handler", 1), ("AIR hand", 1), ("dont stop", 1), ("handler air", 0),
            ("andler", 0), ("...", 2),
        ):
            with self.subTest(said):
                rows = self.read(cache.load, "talkgroup", Filters(said=said))
                self.assertEqual(expected, sum(row.recordings for row in rows))

    def test_said_list_notices_new_transcripts(self):
        self.record("08")
        cache = queries.ListCache()
        connection = index.open_index_for_reading(self.database)
        self.addCleanup(connection.close)
        filters = Filters(said="handler")
        self.assertEqual([], cache.load(connection, "talkgroup", filters))
        self.transcribe()
        self.assertEqual(1, len(cache.load(connection, "talkgroup", filters)))

    def test_transcripts_survive_a_new_index(self):
        self.record("08")
        self.transcribe()
        for path in self.database.parent.glob(self.database.name + "*"):
            path.unlink()
        self.scan()
        self.assertEqual([], self.pending())

    def test_recordings_are_not_changed(self):
        self.record("08")
        path = self.audio / "2025-03-01_08-00-00.wav"
        before = path.read_bytes(), path.stat().st_mtime_ns
        self.transcribe()
        self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))


class InstallationTests(TemporaryFolderTestCase):
    def test_failed_download_is_not_marked_ready(self):
        self.database.parent.mkdir()
        job = transcripts.SpeechJob(self.database)
        with mock.patch.object(transcripts, "find_system_python", lambda: sys.executable), \
                mock.patch.object(job, "_start") as start:
            start.return_value.wait.return_value = 1
            with self.assertRaises(transcripts.TranscriptionError):
                job.install(lambda status: None)
            self.assertFalse(job.files.ready_marker.exists())
            start.return_value.wait.return_value = 0
            job.install(lambda status: None)
        self.assertTrue(job.files.ready_marker.exists())
        self.assertFalse(job.files.are_installed())  # Nothing was really installed.


@unittest.skipUnless(importlib.util.find_spec("numpy"), "Needs NumPy")
class AudioTests(TemporaryFolderTestCase):
    def test_audio_is_resampled(self):
        import numpy

        time_points = numpy.arange(8000) / 8000
        samples = (numpy.sin(2 * numpy.pi * 440 * time_points) * 16000).astype("<i2")
        path = self.audio / "tone.wav"
        with wave.open(str(path), "wb") as recording:
            recording.setparams((1, 2, 8000, 0, "NONE", ""))
            recording.writeframes(samples.tobytes())
        audio = worker.load_audio(str(path))
        self.assertEqual((16000, "float32"), (len(audio), str(audio.dtype)))
        self.assertEqual(440, int(numpy.abs(numpy.fft.rfft(audio)).argmax()))
        self.assertAlmostEqual(16000 / 32768, float(audio.max()), places=2)

    def test_partial_copy_is_still_read(self):
        path = write_wav(self.audio, "cut.wav", declared_data_size=64000)
        self.assertEqual(16000, len(worker.load_audio(str(path))))


if __name__ == "__main__":
    unittest.main()
