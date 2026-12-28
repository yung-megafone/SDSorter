import sqlite3
import unittest
from collections import Counter

import sdsorter
import sdsorter_index as index
import sdsorter_names as names
from sdsorter_names import NameRule, NameUsage, Suggestion
from tests.test_index import TemporaryFolderTestCase
from tests.wav_builder import write_wav

MERGE = NameRule("system", "SC21", "STARCOM21")
TROOPS = NameRule("department", r"ISP Troop (\d+) // (.+)", r"ISP Troop \1 - \2", True)


class RuleTests(unittest.TestCase):
    def test_exact_rules_match_the_whole_name(self):
        self.assertEqual("STARCOM21", MERGE.apply("sc21"))
        self.assertEqual("SC210", MERGE.apply("SC210"))

    def test_regex_rules(self):
        self.assertEqual("ISP Troop 3 - Chicago", TROOPS.apply("ISP Troop 3 // Chicago"))
        self.assertEqual("Old ISP Troop 3 // X", TROOPS.apply("Old ISP Troop 3 // X"))

    def test_rules_apply_in_order_and_per_field(self):
        rules = [NameRule("system", "A", "B"), NameRule("system", "B", "C")]
        self.assertEqual("C", names.apply_rules(rules, "system", "A"))
        self.assertEqual("A", names.apply_rules(rules, "channel", "A"))

    def test_invalid_rules(self):
        for rule in (
            NameRule("system", "", "x"), NameRule("system", "x", " "), NameRule("tgid", "a", "b"),
            NameRule("system", "(", "x", True), NameRule("system", "a", r"\1", True),
        ):
            with self.subTest(rule=rule), self.assertRaises(ValueError):
                rule.validate()

    def test_effects_follow_earlier_rules(self):
        counts = {"system": Counter({"A": 2, "B": 3}), "department": Counter(),
                  "channel": Counter()}
        rules = [NameRule("system", "A", "B"), NameRule("system", "B", "C")]
        effects = names.measure_rule_effects(rules, counts)
        self.assertEqual([([("A", "B")], 2), ([("B", "C")], 5)], effects)

    def test_accepted_suggestions_end_at_one_name(self):
        def suggest(old, new):
            return Suggestion(NameRule("channel", old, new), 1, "")

        rules = names.add_suggested_rules([], [suggest("B", "C"), suggest("A", "B")])
        self.assertEqual({"C"}, {names.apply_rules(rules, "channel", n) for n in "ABC"})
        rules = names.add_suggested_rules([], [suggest("A", "B"), suggest("B", "A")])
        self.assertEqual(1, len({names.apply_rules(rules, "channel", n) for n in "AB"}))


class SuggestionTests(unittest.TestCase):
    def suggest(self, usage, rules=()):
        return {
            (item.rule.field, item.rule.pattern, item.rule.replacement)
            for item in names.suggest_name_rules(
                [NameUsage(*row) for row in usage], list(rules)
            )
        }

    def test_systems_sharing_talkgroups(self):
        usage = [("STARCOM21", "", "", str(t), 9) for t in range(10)]
        usage += [("SC21", "", "", str(t), 1) for t in range(4)]
        usage += [("Other", "", "", str(t), 1) for t in range(8, 20)]
        self.assertEqual({("system", "SC21", "STARCOM21")}, self.suggest(usage))
        self.assertEqual(set(), self.suggest(usage, [MERGE]))

    def test_stray_departments_do_not_link(self):
        usage = [("S", "Boone", "", str(t), 1) for t in range(5)]
        usage += [("S", "Ogle", "", str(t), 999) for t in range(5)]
        usage += [("S", "Boone", "", "50", 9999)]
        self.assertEqual(set(), self.suggest(usage))

    def test_channel_typos_only_on_the_same_talkgroup(self):
        usage = [("S", "", "Law Enforcement", "1", 9), ("S", "", "Law Enforcment", "1", 1),
                 ("S", "", "Law Enforcemnt", "2", 1)]
        self.assertEqual(
            {("channel", "Law Enforcment", "Law Enforcement")}, self.suggest(usage)
        )

    def test_similar_looking_names(self):
        for first, second, expected in (
            ("McHenry County - Law", "McHenry Co. - Law", True),
            ("Sheriff Tac 2", "Sheriff: Tac-2", True),
            ("ISP Troop 1", "ISP Troop 2", False),
            ("North Patrol", "South Patrol", False),
            ("McHenry Co. - SEECOM", "McHenry Co. - NERCOM", False),
        ):
            with self.subTest(first=first, second=second):
                self.assertEqual(expected, names.are_similar(first, second))


class NameRulesInIndexTests(TemporaryFolderTestCase):
    def setUp(self):
        super().setUp()
        for minute, (system, department) in enumerate((
            ("STARCOM21", "ISP Troop 1 - Rockford"), ("SC21", "ISP Troop 1 // Rockford"),
        )):
            write_wav(self.audio, f"2025-03-01_10-{minute:02d}-00.wav",
                      system=system, department=department)

    def stored(self):
        return self.query(
            "SELECT system, raw_system, department, raw_department FROM recordings ORDER BY id"
        )

    def test_rules_apply_to_old_and_new_recordings_and_can_be_undone(self):
        self.scan()
        before = self.stored()
        self.scan(name_rules=[MERGE, TROOPS])
        merged = {("STARCOM21", None, "ISP Troop 1 - Rockford", None),
                  ("STARCOM21", "SC21", "ISP Troop 1 - Rockford", "ISP Troop 1 // Rockford")}
        self.assertEqual(merged, set(self.stored()))

        write_wav(self.audio, "2025-03-02_10-00-00.wav", system="SC21")
        self.scan(name_rules=[MERGE, TROOPS])
        self.assertEqual(("STARCOM21", "SC21"), self.stored()[-1][:2])

        # A changed rule starts again from the name in the recording.
        self.scan(name_rules=[NameRule("system", "SC21", "Other")])
        self.assertEqual({"STARCOM21", "Other"}, {row[0] for row in self.stored()})
        self.scan()
        self.assertEqual(before, self.stored()[:2])

    def test_rules_do_not_create_duplicates_on_rescan(self):
        self.scan(name_rules=[MERGE])
        self.assertEqual(0, self.scan(name_rules=[MERGE]).new_recordings)
        self.assertEqual((2, 2, 0), self.totals())

    def test_version_1_index_is_upgraded(self):
        self.database.parent.mkdir()
        connection = sqlite3.connect(self.database)
        connection.executescript(index.SCHEMA_SQL + "PRAGMA user_version = 1;")
        connection.close()
        self.scan(name_rules=[MERGE])
        self.assertEqual({"STARCOM21"}, {row[0] for row in self.stored()})

    def test_analysis_uses_the_saved_rules(self):
        path = self.database.with_name(names.NAME_RULES_FILENAME)
        path.parent.mkdir()
        names.save_name_rules(path, [MERGE])
        self.assertEqual([MERGE], names.load_name_rules(path))
        results = sdsorter.run_analysis_operation(
            str(self.audio), index_database_path=self.database
        )
        self.assertEqual({"STARCOM21": 2}, dict(results.system_name_counts))

    def test_damaged_rules_file_is_reported(self):
        path = self.root / names.NAME_RULES_FILENAME
        for text in ("{", '[{"field": "x"}]', "[1]", '{"a": 1}'):
            path.write_text(text)
            with self.subTest(text=text), self.assertRaises(ValueError):
                names.load_name_rules(path)


if __name__ == "__main__":
    unittest.main()
