import unittest

import sdsorter_index as index
import sdsorter_queries as queries
from sdsorter_queries import Filters, Subject
from tests.test_index import TemporaryFolderTestCase
from tests.wav_builder import write_wav

FIRE = Subject("talkgroup", "County", "100")
POLICE = Subject("talkgroup", "County", "200")
SIMPLEX = Subject("talkgroup", "Local", "", 155692500)


class ExplorerQueryTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        for name, fields in (
            ("2025-03-01_10-00-00", dict(channel="Fire", unit="UID:1", unit2="UID:2")),
            ("2025-03-01_11-00-00", dict(channel="Fire", unit="UID:1")),
            ("2025-03-02_10-00-00", dict(channel="", unit="Car", unit2="Car", binary_uid=7)),
            ("2025-03-03_10-00-00", dict(channel="Police", tgid="TGID:200", unit="UID:1",
                                         department="Law")),
            ("2025-03-04_10-00-00", dict(channel="Other", system="State", unit="UID:1")),
            ("2025-03-05_10-00-00", dict(channel="Simplex", system="Local", tgid="", unit="",
                                         system_type="Conventional", channel_id="155692500",
                                         frequency="00000000")),
        ):
            write_wav(self.audio, name + ".wav", **fields)
        self.scan()
        self.connection = index.open_index_for_reading(self.database)
        self.addCleanup(self.connection.close)
        self.cache = queries.ListCache()

    def rows(self, kind, **filters):
        rows = self.cache.load(self.connection, kind, Filters(**filters))
        return {row.subject: row for row in rows}

    def test_talkgroup_list(self):
        rows = self.rows("talkgroup")
        self.assertEqual(4, len(rows))
        self.assertEqual(
            ("Fire", 3, 3.0, 3, 2, "2025-03-02 10:00:00"), rows[FIRE][1:]
        )
        self.assertEqual("155.6925 MHz", SIMPLEX.label)
        self.assertEqual(("Simplex", 1), rows[SIMPLEX][1:3])

    def test_one_wrong_name_does_not_rename_a_talkgroup(self):
        write_wav(self.audio, "2025-03-09_10-00-00.wav", channel="Police")
        self.scan()
        self.assertEqual("Fire", self.rows("talkgroup")[FIRE].name)
        details = queries.load_details(self.connection, FIRE, Filters())
        self.assertEqual("Fire", details.name)

    def test_repeaters_sharing_a_tgid_are_separate(self):
        for minute, (system, system_type, frequency) in enumerate((
            ("Plant", "DmrOneFrequency", "04635750"), ("Plant", "DmrOneFrequency", "04613500"),
            ("Trunked", "P25Standard", "08510000"), ("Trunked", "P25Standard", "08520000"),
        )):
            write_wav(self.audio, f"2025-04-01_10-{minute:02d}-00.wav", system=system,
                      system_type=system_type, frequency=frequency, tgid="TGID:1", channel="")
        self.scan()
        labels = {
            (subject.system, subject.label): (row.name, row.recordings)
            for subject, row in self.rows("talkgroup").items()
            if subject.system in ("Plant", "Trunked")
        }
        self.assertEqual(
            {
                ("Plant", "1 @ 463.5750 MHz"): ("Main Site", 1),
                ("Plant", "1 @ 461.3500 MHz"): ("Main Site", 1),
                ("Trunked", "1"): ("", 2),
            },
            labels,
        )
        repeater = Subject("talkgroup", "Plant", "1", 463575000)
        details = queries.load_details(self.connection, repeater, Filters())
        self.assertEqual(1, details.recordings)
        radio = queries.load_details(
            self.connection, Subject("radio", "Plant", "1"), Filters()
        )
        self.assertEqual(2, len(radio.related))
        summary = index.summarize_folder(self.database, str(self.audio))
        self.assertIn(("Plant", "1 @ 463.5750 MHz", "", 1), summary.talkgroups)

    def test_radios_are_separate_per_system(self):
        rows = self.rows("radio")
        self.assertEqual((3, 3.0, 2, 2), rows[Subject("radio", "County", "1")][2:6])
        self.assertEqual((1, 1.0, 1, 1), rows[Subject("radio", "State", "1")][2:6])
        self.assertEqual("Car", rows[Subject("radio", "County", "7")].name)

    def test_filters(self):
        for filters, expected in (
            (dict(system="County"), {FIRE, POLICE}),
            (dict(department="Law"), {POLICE}),
            (dict(first_day="2025-03-03", last_day="2025-03-03"), {POLICE}),
            (dict(search="poli"), {POLICE}),
            (dict(search="155.69"), {SIMPLEX}),
            (dict(search="7"), {FIRE}),  # UID 7 was only heard on Fire.
            (dict(search="100%"), set()),
        ):
            with self.subTest(**filters):
                self.assertEqual(expected, set(self.rows("talkgroup", **filters)))
        self.assertEqual(
            {"1", "2", "7"},
            {s.identifier for s in self.rows("radio", search="100", system="County")},
        )

    def test_talkgroup_details(self):
        details = queries.load_details(self.connection, FIRE, Filters())
        self.assertEqual(("Fire", 3, 3.0, 5), (
            details.name, details.recordings, details.airtime, details.usual_hours.days_covered))
        self.assertEqual({"2025-03-01": 2, "2025-03-02": 1}, details.recordings_per_day)
        self.assertEqual(1, details.recordings_per_weekday_hour[5, 11])  # Saturday
        self.assertEqual(
            {("1", "", 2), ("2", "", 1), ("7", "Car", 1)},
            {(r.subject.identifier, r.name, r.recordings) for r in details.related},
        )

    def test_activity_uses_the_whole_index_within_the_dates(self):
        details = queries.load_details(self.connection, FIRE, Filters())
        self.assertEqual((2, 5, False), details.usual_hours[:3])
        # The gap to the next day holds over an hour without any recording, so
        # only the one from 10:00:01 to 11:00:00 counts.
        self.assertEqual((3, 1.5, 3599), details.bursts)
        limited = queries.load_details(
            self.connection, FIRE, Filters(first_day="2025-03-02", last_day="2025-03-04")
        )
        self.assertEqual((1, 3), limited.usual_hours[:2])
        radio = queries.load_details(
            self.connection, Subject("radio", "County", "1"), Filters(department="Law")
        )
        self.assertEqual((1, 5), radio.usual_hours[:2])
        self.assertIsNone(radio.bursts)

    def test_radio_details(self):
        radio = Subject("radio", "County", "1")
        details = queries.load_details(self.connection, radio, Filters())
        self.assertEqual([FIRE, POLICE], [r.subject for r in details.related])
        self.assertAlmostEqual(2 / 3, details.related[0].share)
        limited = queries.load_details(self.connection, radio, Filters(department="Law"))
        self.assertEqual(1, limited.recordings)

    def test_details_without_matches(self):
        details = queries.load_details(self.connection, FIRE, Filters(first_day="2030-01-01"))
        self.assertEqual((0, "", []), (details.recordings, details.name, details.related))

    def test_recording_pages(self):
        first = queries.load_recordings(self.connection, FIRE, Filters(), limit=2)
        second = queries.load_recordings(self.connection, FIRE, Filters(), first[-1], 2)
        self.assertEqual(
            ["2025-03-02 10:00:00", "2025-03-01 11:00:00", "2025-03-01 10:00:00"],
            [row.started_at for row in first + second],
        )
        self.assertEqual("Car (7)", first[0].radios)
        everything = list(queries.iter_all_recordings(self.connection, FIRE, Filters()))
        self.assertEqual(first + second, everything)

    def test_existing_copy_is_preferred_over_a_missing_one(self):
        name = "2025-03-02_10-00-00.wav"
        copy = self.audio / "z" / name
        copy.parent.mkdir()
        (self.audio / name).rename(copy)
        self.scan()
        row = queries.load_recordings(self.connection, FIRE, Filters())[0]
        self.assertEqual((str(copy), False), (row.path, row.is_missing))

    def test_lists_refresh_after_a_scan(self):
        self.assertEqual(3, self.rows("talkgroup")[FIRE].recordings)
        write_wav(self.audio, "2025-03-06_10-00-00.wav")
        self.scan()
        self.assertEqual(4, self.rows("talkgroup")[FIRE].recordings)


if __name__ == "__main__":
    unittest.main()
