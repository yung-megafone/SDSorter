"""
Name rules: treat different spellings of a system, department or channel as one.

Rules change only the index. The names stored in the recordings are kept in the
raw_ columns, so removing a rule restores them. This module has no GUI imports.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable, NamedTuple

NAME_RULES_FILENAME = "sdsorter_name_rules.json"
FIELDS = ("system", "department", "channel")

# Suggest a merge if the smaller name shares this much with the larger one.
MINIMUM_SHARED_TALKGROUPS = 3
MINIMUM_SHARED_SHARE = 0.6
# The scanner sometimes stores the previous channel's names. A name must be on
# this share of a talkgroup's recordings to count as belonging to it.
MINIMUM_SHARE_OF_TALKGROUP = 0.02
# Spelling similarity, from 0 to 1, that counts as a likely typo.
TYPO_SIMILARITY = 0.85
WORD_SIMILARITY = 0.75


@dataclass(frozen=True)
class NameRule:
    """Replace a whole name. Both kinds of match ignore upper and lower case."""

    field: str
    pattern: str
    replacement: str
    is_regex: bool = False

    def validate(self) -> None:
        """Raise ValueError with a readable reason if the rule cannot work."""
        if self.field not in FIELDS:
            raise ValueError(f"Unknown field: {self.field}")
        if not self.pattern.strip() or not self.replacement.strip():
            raise ValueError("Both names are required.")
        if self.is_regex:
            try:
                re.compile(self.pattern).sub(self.replacement, "")
            except (re.error, IndexError) as regex_error:
                raise ValueError(f"Invalid regular expression: {regex_error}") from None

    def apply(self, name: str) -> str:
        if not self.is_regex:
            matches = name.casefold() == self.pattern.strip().casefold()
            return self.replacement.strip() if matches else name
        match = re.fullmatch(self.pattern, name, re.IGNORECASE)
        return match.expand(self.replacement).strip() or name if match else name


def apply_rules(rules: Iterable[NameRule], field: str, name: str) -> str:
    """Apply every rule for a field in order, each to the result of the last."""
    for rule in rules:
        if rule.field == field and name:
            name = rule.apply(name)
    return name


def load_name_rules(path: Path) -> list[NameRule]:
    """
    Load the rules. A damaged file raises ValueError instead of being ignored,
    because ignoring it would undo every merge.
    """
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    try:
        rules = [NameRule(**values) for values in json.loads(text)]
        for rule in rules:
            rule.validate()
    except (TypeError, AttributeError, ValueError) as rule_error:
        raise ValueError(f"The name rules in {path} are not valid: {rule_error}") from None
    return rules


def save_name_rules(path: Path, rules: Iterable[NameRule]) -> None:
    temporary_path = Path(path).with_suffix(".tmp")
    temporary_path.write_text(
        json.dumps([asdict(rule) for rule in rules], indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    os.replace(temporary_path, path)


# ------------------------------------------------------------
# Applying rules to the index
# ------------------------------------------------------------

def build_rules_digest(rules: Iterable[NameRule]) -> str:
    text = json.dumps([asdict(rule) for rule in rules])
    return hashlib.blake2b(text.encode(), digest_size=16).hexdigest()


def apply_rules_to_index(connection: sqlite3.Connection, rules: list[NameRule]) -> int:
    """Rename indexed recordings to match the rules. Returns how many changed."""
    digest = build_rules_digest(rules)
    if connection.execute(
        "SELECT 1 FROM index_state WHERE name = 'name_rules' AND value = ?", (digest,)
    ).fetchone():
        return 0

    changed_recordings = 0
    try:
        for field in FIELDS:
            original = f"IFNULL(raw_{field}, {field})"
            changes = []
            for original_name, current_name in connection.execute(
                f"SELECT DISTINCT {original}, {field} FROM recordings"
            ).fetchall():
                new_name = apply_rules(rules, field, original_name or "")
                if new_name != (current_name or ""):
                    changes.append((original_name, new_name))
            if not changes:
                continue
            connection.execute(
                "CREATE TEMP TABLE name_changes (original TEXT PRIMARY KEY, new_name TEXT)"
            )
            connection.executemany(
                "INSERT OR REPLACE INTO name_changes VALUES (?, ?)", changes
            )
            changed_recordings += connection.execute(
                f"UPDATE recordings SET raw_{field} = {original}, {field} ="
                f" (SELECT new_name FROM name_changes WHERE original = {original})"
                f" WHERE {original} IN (SELECT original FROM name_changes)"
            ).rowcount
            connection.execute(
                f"UPDATE recordings SET raw_{field} = NULL WHERE raw_{field} = {field}"
            )
            connection.execute("DROP TABLE name_changes")
        connection.execute(
            "INSERT OR REPLACE INTO index_state VALUES ('name_rules', ?)", (digest,)
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise
    return changed_recordings


# ------------------------------------------------------------
# Suggestions
# ------------------------------------------------------------

class NameUsage(NamedTuple):
    """How often one original name occurs on one talkgroup."""

    system: str
    department: str
    channel: str
    talkgroup: str  # Empty without a TGID
    recordings: int


class Suggestion(NamedTuple):
    rule: NameRule
    recordings: int
    reason: str


def load_name_usage(connection: sqlite3.Connection) -> list[NameUsage]:
    """Load the original names, before any rule."""
    return [
        NameUsage(*row)
        for row in connection.execute(
            "SELECT IFNULL(raw_system, system), IFNULL(raw_department, department),"
            " IFNULL(raw_channel, channel), tgid, COUNT(*)"
            " FROM recordings GROUP BY 1, 2, 3, 4"
        )
    ]


def count_names(usage: Iterable[NameUsage]) -> dict[str, Counter]:
    """Count recordings per original name, for each field."""
    counts: dict[str, Counter] = {field: Counter() for field in FIELDS}
    for row in usage:
        for field in FIELDS:
            name = getattr(row, field)
            if name:
                counts[field][name] += row.recordings
    return counts


def have_same_numbers(first: str, second: str) -> bool:
    """'Troop 1' and 'Troop 2' look alike but are never typos of each other."""
    return re.findall(r"\d+", first) == re.findall(r"\d+", second)


def measure_similarity(first: str, second: str) -> float:
    return difflib.SequenceMatcher(None, first, second).ratio()


def are_similar(first: str, second: str) -> bool:
    """
    Tell typos and abbreviations from different names that look alike.

    'Law Enforcment' matches 'Law Enforcement', but 'South Patrol' does not
    match 'North Patrol': every changed word must itself be similar.
    """
    first, second = first.casefold(), second.casefold()
    if not have_same_numbers(first, second):
        return False
    first_words, second_words = re.findall(r"\w+", first), re.findall(r"\w+", second)
    if first_words != second_words and measure_similarity(first, second) < TYPO_SIMILARITY:
        return False
    for operation, start, end, other_start, other_end in difflib.SequenceMatcher(
        None, first_words, second_words
    ).get_opcodes():
        if operation != "replace":
            continue
        if end - start != other_end - other_start:
            return False
        for word, other in zip(first_words[start:end], second_words[other_start:other_end]):
            is_abbreviation = word.startswith(other) or other.startswith(word)
            if not is_abbreviation and measure_similarity(word, other) < WORD_SIMILARITY:
                return False
    return bool(first_words)


def suggest_name_rules(usage: list[NameUsage], rules: list[NameRule]) -> list[Suggestion]:
    """
    Suggest merging rare names into common ones, on top of the existing rules.

    Systems and departments are compared by the talkgroups they share, and by
    spelling. Channel names are only compared on the same talkgroup, where a
    similar name is a typo or an edit.
    """
    counts: dict[tuple, Counter] = defaultdict(Counter)
    names_on_talkgroup: dict[tuple, Counter] = defaultdict(Counter)
    for row in usage:
        system = apply_rules(rules, "system", row.system)
        department = apply_rules(rules, "department", row.department)
        channel = apply_rules(rules, "channel", row.channel)
        for group, name in (
            (("system",), system),
            (("department", system), department),
            (("channel", system, row.talkgroup), channel if row.talkgroup else ""),
        ):
            if name:
                counts[group][name] += row.recordings
                if row.talkgroup and group[0] != "channel":
                    names_on_talkgroup[group, row.talkgroup][name] += row.recordings

    talkgroups: dict[tuple, set] = defaultdict(set)
    for (group, talkgroup), names in names_on_talkgroup.items():
        # Rare systems still count: a talkgroup is not mislabelled across systems.
        minimum = sum(names.values()) * MINIMUM_SHARE_OF_TALKGROUP
        for name, recordings in names.items():
            if group[0] == "system" or recordings >= minimum:
                talkgroups[(*group, name)].add(talkgroup)

    best: dict[tuple[str, str], Suggestion] = {}
    for group, names in counts.items():
        field = group[0]
        ordered = [name for name, _ in names.most_common()]
        for position, name in enumerate(ordered):
            own = talkgroups[(*group, name)]
            matches = []
            for candidate in ordered[:position]:  # Only names used more often.
                shared = len(own & talkgroups[(*group, candidate)])
                has_shared = (
                    shared >= MINIMUM_SHARED_TALKGROUPS
                    and shared >= len(own) * MINIMUM_SHARED_SHARE
                    and have_same_numbers(name, candidate)
                )
                is_similar = are_similar(name, candidate)
                if has_shared or is_similar:
                    matches.append((is_similar, shared, candidate))
            if not matches:
                continue
            # max() keeps the first of equals, which is the more common name.
            is_similar, shared, candidate = max(matches, key=lambda match: match[:2])
            reasons = []
            if is_similar:
                reasons.append("similar spelling")
            if shared:
                reasons.append(f"shares {shared} of its {len(own)} talkgroups")
            if field == "channel":
                reasons.append("same talkgroup")
            suggestion = Suggestion(
                NameRule(field, name, candidate), names[name], ", ".join(reasons)
            )
            known = best.get((field, name))
            if known is None or suggestion.recordings > known.recordings:
                best[field, name] = suggestion
    return sorted(
        best.values(), key=lambda item: (FIELDS.index(item.rule.field), -item.recordings)
    )


def add_suggested_rules(
    rules: list[NameRule], suggestions: Iterable[Suggestion]
) -> list[NameRule]:
    """Append accepted suggestions, so that A -> B and B -> C both end at C."""
    accepted = [suggestion.rule for suggestion in suggestions]
    targets = {(rule.field, rule.pattern): rule.replacement for rule in accepted}
    added = []
    for rule in accepted:
        final_name = rule.replacement
        visited = {rule.pattern}
        while final_name not in visited and (rule.field, final_name) in targets:
            visited.add(final_name)
            final_name = targets[rule.field, final_name]
        if final_name in visited:  # A -> B and B -> A: keep only the first.
            del targets[rule.field, rule.pattern]
            continue
        added.append(NameRule(rule.field, rule.pattern, final_name))
    return rules + added


class RuleEffect(NamedTuple):
    renamed: list[tuple[str, str]]  # (name before this rule, name after it)
    recordings: int


def measure_rule_effects(
    rules: Iterable[NameRule], counts: dict[str, Counter]
) -> list[RuleEffect]:
    """Return what each rule changes, given the original names and earlier rules."""
    current_names = {field: Counter(names) for field, names in counts.items()}
    effects = []
    for rule in rules:
        renamed, recordings = [], 0
        names_after: Counter = Counter()
        for name, count in current_names[rule.field].items():
            new_name = rule.apply(name)
            names_after[new_name] += count
            if new_name != name:
                renamed.append((name, new_name))
                recordings += count
        current_names[rule.field] = names_after
        effects.append(RuleEffect(renamed, recordings))
    return effects
