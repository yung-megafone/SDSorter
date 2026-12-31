import unittest

import sdsorter_activity as activity
from sdsorter_activity import HourCoverage

MINUTE, HOUR = 60, 3600


def days(count, hours, first=1):
    return [(f"2025-03-{day:02d}", hour) for day in range(first, first + count) for hour in hours]


class UsualHoursTests(unittest.TestCase):
    def describe(self, heard, covered):
        return activity.describe_usual_hours(activity.calculate_usual_hours(heard, covered))

    def test_example_from_the_spec(self):
        self.assertEqual(
            "Heard on 12 of 30 covered days, mostly 06:00-09:00",
            self.describe(days(12, (6, 7, 8)), days(30, range(24))),
        )

    def test_activity_across_midnight(self):
        self.assertEqual(
            "Heard on 10 of 10 covered days, mostly 22:00-02:00",
            self.describe(days(10, (22, 23, 0, 1)), days(10, range(24))),
        )

    def test_minimum_data(self):
        for heard, covered, is_enough in ((3, 5, True), (2, 5, False), (3, 4, False)):
            with self.subTest(heard=heard, covered=covered):
                result = activity.calculate_usual_hours(
                    days(heard, [6]), days(covered, range(24))
                )
                self.assertEqual(is_enough, result.has_enough_data)
        self.assertIn("Not enough data yet", self.describe(days(2, [6]), days(5, [6])))

    def test_rate_uses_the_days_covered_in_that_hour(self):
        # 03:00 was covered on 4 days and heard on all of them; 12:00 was heard
        # on 4 of 20 days, which is under half the peak rate.
        covered = days(20, [12]) + days(4, [3])
        self.assertEqual(
            [(3, 4)],
            activity.calculate_usual_hours(days(4, [3, 12]), covered).ranges,
        )

    def test_half_the_peak_is_included(self):
        heard = days(10, [6]) + days(5, [9]) + days(4, [15])
        self.assertEqual(
            [(6, 7), (9, 10)],
            activity.calculate_usual_hours(heard, days(10, range(24))).ranges,
        )

    def test_a_single_day_neither_counts_nor_sets_the_peak(self):
        # 03:00 was covered once and heard once: a rate of 100%.
        heard = days(4, [6]) + days(1, [3])
        covered = days(10, [6]) + days(1, [3])
        self.assertEqual([(6, 7)], activity.calculate_usual_hours(heard, covered).ranges)

    def test_wording(self):
        covered = days(10, range(24))
        self.assertIn("at all hours", self.describe(covered, covered))
        self.assertIn(
            "no regular hours", self.describe([("2025-03-01", 1), ("2025-03-02", 5),
                                               ("2025-03-03", 9)], covered))
        self.assertIn(
            "mostly 02:00-03:00, 06:00-07:00 and 12:00-13:00",
            self.describe(days(5, (2, 6, 12)), covered),
        )


class BurstTests(unittest.TestCase):
    def test_break_after_ten_minutes_from_the_end(self):
        recordings = [(0, 60), (60 + 599, 700), (700 + 600, 1310)]
        self.assertEqual([(0, 700), (1300, 1310)], activity.group_into_bursts(recordings))

    def test_median_gap_and_bursts_per_day(self):
        starts = [0, 30 * MINUTE, 60 * MINUTE, 10 * HOUR, activity.SECONDS_PER_DAY]
        summary = activity.summarize_bursts([(s, s) for s in starts], [])
        self.assertEqual((5, 2.5), summary[:2])  # 4 on the first day, 1 on the second
        # Gaps: 30 min, 30 min, 9 h and 14 h
        self.assertEqual((30 * MINUTE + 9 * HOUR) / 2, summary.typical_gap_seconds)

    def test_gaps_with_scanner_silence_are_left_out(self):
        recordings = [(0, 0), (20 * MINUTE, 20 * MINUTE), (10 * HOUR, 10 * HOUR)]
        silences = [(HOUR, 3 * HOUR)]
        self.assertEqual(
            20 * MINUTE, activity.summarize_bursts(recordings, silences).typical_gap_seconds
        )
        only_gap = activity.summarize_bursts(recordings[1:], silences)
        self.assertIsNone(only_gap.typical_gap_seconds)
        self.assertEqual("Typically 2 bursts per active day", activity.describe_bursts(only_gap))

    def test_silence_that_ends_or_starts_at_a_burst(self):
        recordings = [(5 * HOUR, 5 * HOUR), (5.5 * HOUR, 5.5 * HOUR)]
        silences = [(3 * HOUR, 5 * HOUR), (5.5 * HOUR, 8 * HOUR)]
        self.assertEqual(
            30 * MINUTE, activity.summarize_bursts(recordings, silences).typical_gap_seconds
        )

    def test_no_recordings(self):
        self.assertIsNone(activity.summarize_bursts([], []))


class SilenceTests(unittest.TestCase):
    def test_sixty_minutes_or_more(self):
        coverage = [
            HourCoverage("d", 0, 0, 10 * MINUTE),
            HourCoverage("d", 1, 70 * MINUTE, 80 * MINUTE),  # exactly 60 minutes
            HourCoverage("d", 2, 139 * MINUTE, 140 * MINUTE),  # 59 minutes
        ]
        self.assertEqual(
            [(10 * MINUTE, 70 * MINUTE)], activity.find_scanner_silences(coverage)
        )


class SecondsTests(unittest.TestCase):
    def test_across_midnight_and_a_year(self):
        cache = {}
        before = activity.convert_to_seconds("2025-12-31 23:59:58", cache)
        after = activity.convert_to_seconds("2026-01-01 00:00:03", cache)
        self.assertEqual(5, after - before)


if __name__ == "__main__":
    unittest.main()
