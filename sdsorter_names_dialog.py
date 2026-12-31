"""Dialog for merging different spellings of systems, departments and channels."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox, ttk
from typing import NamedTuple, Optional

import sdsorter_names as names
from sdsorter_explorer import Column, ExplorerPanel, Table
from sdsorter_index import open_index, open_index_for_reading
from sdsorter_names import NameRule, Suggestion

PREVIEW_LINES = 4

INTRODUCTION = (
    "Rules rename systems, departments and channels in the index, from top to bottom. "
    "Your recordings are never changed, and removing a rule brings the old names back."
)
REGEX_HINT = (
    r"The pattern must match the whole name. Example: ISP Troop (\d+) // (.+) replaced "
    r"with ISP Troop \1 - \2"
)


class RuleRow(NamedTuple):
    position: int
    rule: NameRule
    recordings: int


RULE_COLUMNS = [
    Column("Name or pattern", 300, lambda row: row.rule.pattern,
           lambda row: row.rule.pattern.lower()),
    Column("Order", 60, lambda row: str(row.position + 1), lambda row: row.position),
    Column("Field", 95, lambda row: row.rule.field.capitalize(), lambda row: row.rule.field),
    Column("Match", 65, lambda row: "Regex" if row.rule.is_regex else "Exact",
           lambda row: row.rule.is_regex),
    Column("Replace with", 280, lambda row: row.rule.replacement,
           lambda row: row.rule.replacement.lower()),
    Column("Recordings", 110, lambda row: f"{row.recordings:,}",
           lambda row: row.recordings, is_number=True),
]
SUGGESTION_COLUMNS = [
    Column("Name", 260, lambda row: row.rule.pattern, lambda row: row.rule.pattern.lower()),
    Column("Field", 95, lambda row: row.rule.field.capitalize(),
           lambda row: (names.FIELDS.index(row.rule.field), -row.recordings)),
    Column("Merge into", 260, lambda row: row.rule.replacement,
           lambda row: row.rule.replacement.lower()),
    Column("Recordings", 110, lambda row: f"{row.recordings:,}",
           lambda row: row.recordings, is_number=True),
    Column("Why", 300, lambda row: row.reason, lambda row: row.reason),
]


class NamesDialog(tk.Toplevel):
    def __init__(self, explorer: ExplorerPanel):
        super().__init__(explorer, background=explorer.palette.background)
        self.title("Names")
        self.geometry("1040x780")
        self.minsize(820, 640)
        self.transient(explorer.winfo_toplevel())
        self.explorer = explorer
        self.rules_path = explorer.database_path.with_name(names.NAME_RULES_FILENAME)

        self.rules: list[NameRule] = []
        self._usage: list = []
        self._counts = names.count_names([])
        self._edited_position: Optional[int] = None  # None while adding a rule
        self._suggestion_request = 0

        self._build()
        self._set_enabled(False)
        try:
            self.rules = names.load_name_rules(self.rules_path)
        except (OSError, ValueError) as load_error:
            self._set_status(str(load_error), is_error=True)
            return
        self._set_status("Reading names...")
        explorer.run_in_background(self._load_usage, self._show_usage, self._show_error)

    # -------------------------
    # Construction
    # -------------------------

    def _frame(self, **pack_options) -> ttk.Frame:
        frame = ttk.Frame(self, style="Explorer.TFrame")
        frame.pack(**{"fill": "x", "padx": 12, "pady": 4, **pack_options})
        return frame

    def _build(self) -> None:
        explorer = self.explorer
        label, button = explorer._label, explorer._button

        label(self, INTRODUCTION, wraplength=1000, justify="left").pack(
            fill="x", padx=12, pady=(12, 4)
        )

        # Packed from the bottom first, so small windows shrink the tables.
        actions = self._frame(side="bottom", pady=(4, 12))
        self.status_label = label(actions)
        self.status_label.pack(side="left", fill="x", expand=True)
        self.cancel_button = button(actions, "Cancel", self.destroy)
        self.cancel_button.pack(side="right", padx=(6, 0))
        self.save_button = button(actions, "Save and apply", self._save)
        self.save_button.pack(side="right")

        self.accept_button = button(
            self._frame(side="bottom"), "Accept selected (Ctrl or Shift for several)",
            self._accept_suggestions,
        )
        self.accept_button.pack(side="left")

        rules_frame = self._frame(fill="both", expand=True)
        self.rules_table = Table(
            rules_frame, RULE_COLUMNS, explorer.palette, self._edit_rule, sort_column=1
        )
        self.rules_table.tree.configure(height=5)
        self.rules_table.pack(fill="both", expand=True)

        rule_actions = self._frame()
        self.rule_buttons = [
            button(rule_actions, "Remove", self._remove_rule),
            button(rule_actions, "Move up", lambda: self._move_rule(-1)),
            button(rule_actions, "Move down", lambda: self._move_rule(1)),
        ]
        for rule_button in self.rule_buttons:
            rule_button.pack(side="left", padx=(0, 6))

        form = self._frame(pady=(10, 0))
        form.grid_columnconfigure(3, weight=1)
        form.grid_columnconfigure(5, weight=1)
        self.field_box = ttk.Combobox(
            form, state="readonly", width=12, style="Explorer.TCombobox",
            values=[field.capitalize() for field in names.FIELDS],
        )
        self.field_box.set("System")
        self.match_box = ttk.Combobox(
            form, state="readonly", width=7, style="Explorer.TCombobox",
            values=["Exact", "Regex"],
        )
        self.match_box.set("Exact")
        self.pattern_entry = ttk.Entry(form, style="Explorer.TEntry")
        self.replacement_entry = ttk.Entry(form, style="Explorer.TEntry")
        self.field_box.grid(row=0, column=0, padx=(0, 6))
        self.match_box.grid(row=0, column=1, padx=(0, 10))
        label(form, "Name").grid(row=0, column=2, padx=(0, 4))
        self.pattern_entry.grid(row=0, column=3, sticky="ew", padx=(0, 10))
        label(form, "Replace with").grid(row=0, column=4, padx=(0, 4))
        self.replacement_entry.grid(row=0, column=5, sticky="ew", padx=(0, 10))
        self.apply_rule_button = button(form, "Add rule", self._apply_form)
        self.apply_rule_button.grid(row=0, column=6, padx=(0, 6))
        self.clear_button = button(form, "Clear", self._clear_form)
        self.clear_button.grid(row=0, column=7)
        self.preview_label = label(self, "\n" * PREVIEW_LINES, justify="left", wraplength=1000)
        self.preview_label.pack(fill="x", padx=12, pady=(4, 6))
        for widget, event in (
            (self.field_box, "<<ComboboxSelected>>"), (self.match_box, "<<ComboboxSelected>>"),
            (self.pattern_entry, "<KeyRelease>"), (self.replacement_entry, "<KeyRelease>"),
        ):
            widget.bind(event, lambda _event: self._update_preview())
        for entry in (self.pattern_entry, self.replacement_entry):
            entry.bind("<Return>", lambda _event: self._apply_form())

        label(self, "Suggestions. Check each one: similar names are not always the same.").pack(
            fill="x", padx=12
        )
        suggestions_frame = self._frame(fill="both", expand=True)
        self.suggestions_table = Table(
            suggestions_frame, SUGGESTION_COLUMNS, explorer.palette, self._fill_from_suggestion,
            sort_column=1, allows_many=True,
        )
        self.suggestions_table.tree.configure(height=7)
        self.suggestions_table.pack(fill="both", expand=True)

    def _set_enabled(self, is_enabled: bool) -> None:
        state = ["!disabled" if is_enabled else "disabled"]
        for widget in (
            *self.rule_buttons, self.apply_rule_button, self.clear_button,
            self.accept_button, self.save_button,
        ):
            widget.state(state)

    def _set_status(self, text: str, is_error: bool = False) -> None:
        palette = self.explorer.palette
        self.status_label.configure(
            text=text, foreground=palette.error if is_error else palette.text
        )

    def _show_error(self, error: Exception) -> None:
        if self.winfo_exists():
            self._set_status(str(error), is_error=True)

    # -------------------------
    # Loading
    # -------------------------

    def _load_usage(self) -> list:
        open_index(self.explorer.database_path).close()  # Upgrades an older index.
        connection = open_index_for_reading(self.explorer.database_path)
        try:
            return names.load_name_usage(connection)
        finally:
            connection.close()

    def _show_usage(self, usage: list) -> None:
        if not self.winfo_exists():
            return
        self._usage = usage
        self._counts = names.count_names(usage)
        self._set_enabled(True)
        self._refresh_rules()
        self._clear_form()

    def _refresh_rules(self, selected_position: Optional[int] = None) -> None:
        effects = names.measure_rule_effects(self.rules, self._counts)
        self.rules_table.set_rows(
            [
                RuleRow(position, rule, effect.recordings)
                for position, (rule, effect) in enumerate(zip(self.rules, effects))
            ]
        )
        if selected_position is not None:
            self.rules_table.select_row(lambda row: row.position == selected_position)
        self._suggestion_request += 1
        request, usage, rules = self._suggestion_request, self._usage, list(self.rules)
        self._set_status("Looking for suggestions...")
        self.explorer.run_in_background(
            lambda: (request, names.suggest_name_rules(usage, rules)),
            self._show_suggestions,
            self._show_error,
        )

    def _show_suggestions(self, result: tuple[int, list[Suggestion]]) -> None:
        request, suggestions = result
        if self.winfo_exists() and request == self._suggestion_request:
            self.suggestions_table.set_rows(suggestions)
            self._set_status(f"{len(self.rules)} rules, {len(suggestions)} suggestions")

    # -------------------------
    # Editing
    # -------------------------

    def _read_form(self) -> NameRule:
        return NameRule(
            self.field_box.get().lower(),
            self.pattern_entry.get().strip(),
            self.replacement_entry.get().strip(),
            self.match_box.get() == "Regex",
        )

    def _fill_form(self, rule: NameRule) -> None:
        self.field_box.set(rule.field.capitalize())
        self.match_box.set("Regex" if rule.is_regex else "Exact")
        for entry, text in (
            (self.pattern_entry, rule.pattern), (self.replacement_entry, rule.replacement)
        ):
            entry.delete(0, "end")
            entry.insert(0, text)
        self.apply_rule_button.configure(
            text="Add rule" if self._edited_position is None else "Update rule"
        )
        self._update_preview()

    def _clear_form(self) -> None:
        self._edited_position = None
        self.rules_table.tree.selection_set(())
        self._fill_form(NameRule(self.field_box.get().lower(), "", "",
                                 self.match_box.get() == "Regex"))

    def _edit_rule(self, row: RuleRow) -> None:
        self._edited_position = row.position
        self._fill_form(row.rule)

    def _fill_from_suggestion(self, suggestion: Suggestion) -> None:
        self._edited_position = None
        self.rules_table.tree.selection_set(())
        self._fill_form(suggestion.rule)

    def _update_preview(self) -> None:
        """Show which names the rule in the form would change."""
        rule = self._read_form()
        lines, is_error = [], False
        if rule.is_regex:
            lines.append(REGEX_HINT)
        if rule.pattern and rule.replacement:
            try:
                rule.validate()
            except ValueError as rule_error:
                lines.append(str(rule_error))
                is_error = True
            else:
                position = (
                    len(self.rules) if self._edited_position is None else self._edited_position
                )
                effect = names.measure_rule_effects(
                    self.rules[:position] + [rule], self._counts
                )[-1]
                noun = "name" if len(effect.renamed) == 1 else "names"
                lines.append(
                    f"Changes {len(effect.renamed):,} {noun},"
                    f" {effect.recordings:,} recordings:" if effect.renamed
                    else "Matches no name that still needs changing."
                )
                shown = PREVIEW_LINES - len(lines)
                lines += [f"    {old}  →  {new}" for old, new in effect.renamed[:shown]]
                if len(effect.renamed) > shown:
                    lines.append(f"    and {len(effect.renamed) - shown:,} more")
        lines += [""] * (PREVIEW_LINES + 1 - len(lines))  # Keeps the layout still.
        palette = self.explorer.palette
        self.preview_label.configure(
            text="\n".join(lines), foreground=palette.error if is_error else palette.muted
        )

    def _apply_form(self) -> None:
        if self.apply_rule_button.instate(["disabled"]):
            return
        rule = self._read_form()
        try:
            rule.validate()
        except ValueError as rule_error:
            self._set_status(str(rule_error), is_error=True)
            return
        if self._edited_position is None:
            self.rules.append(rule)
        else:
            self.rules[self._edited_position] = rule
        self._refresh_rules()
        self._clear_form()

    def _remove_rule(self) -> None:
        for row in self.rules_table.selected_rows():
            del self.rules[row.position]
            self._refresh_rules()
            self._clear_form()

    def _move_rule(self, step: int) -> None:
        for row in self.rules_table.selected_rows():
            target = row.position + step
            if 0 <= target < len(self.rules):
                self.rules.insert(target, self.rules.pop(row.position))
                self._refresh_rules(target)
                self._edited_position = target
                self._update_preview()

    def _accept_suggestions(self) -> None:
        accepted = self.suggestions_table.selected_rows()
        if accepted:
            self.rules = names.add_suggested_rules(self.rules, accepted)
            self._refresh_rules()
            self._clear_form()

    # -------------------------
    # Saving
    # -------------------------

    def _save(self) -> None:
        if self.explorer.is_index_busy():
            messagebox.showinfo(
                "Index busy", "Wait for the analysis to finish, then save again.", parent=self
            )
            return
        rules = list(self.rules)
        self._set_enabled(False)
        self.explorer.is_applying_names = True
        self._set_status("Applying rules. This can take a while on a large index...")

        def work() -> int:
            connection = open_index(self.explorer.database_path)
            try:
                changed = names.apply_rules_to_index(connection, rules)
            finally:
                connection.close()
            names.save_name_rules(self.rules_path, rules)
            return changed

        self.explorer.run_in_background(work, self._finish_saving, self._handle_save_error)

    def _finish_saving(self, _changed_recordings: int) -> None:
        self.explorer.is_applying_names = False
        if self.winfo_exists():
            self.destroy()
        self.explorer.reload_after_renaming()

    def _handle_save_error(self, error: Exception) -> None:
        self.explorer.is_applying_names = False
        if self.winfo_exists():
            self._set_enabled(True)
        self._show_error(error)
