# Merging names

The scanner writes the system, department and channel name into each recording as they were programmed at that moment. Rename something, or fix a typo, and old and new recordings no longer match. Name rules bring them back together.

Rules change **only the index**. Your recordings are never touched, the original names are kept, and removing a rule brings them back.

Open the window with **Names...** on the Explore tab. Run Analyze first, so there are names to work with.

![The Names window with one rule, a regex being typed and several suggestions](images/names.png)

## The quick way: suggestions

SDSorter looks for names that probably mean the same thing. The **Why** column gives the reason:

- **shares 4 of its 4 talkgroups**: both names were used for the same talkgroup IDs
- **similar spelling**: a likely typo or abbreviation
- **same talkgroup**: two similar channel names on one talkgroup ID

To use them:

1. Select the ones that are right. Hold Ctrl or Shift to select several.
2. Press **Accept selected**.
3. Press **Save and apply**.

Check each one. Two departments can share talkgroups and still be different. Suggestions always merge the less common name into the more common one. If you prefer the other name, double-click the suggestion to put it in the form, and change it there.

## Writing a rule

Choose the field, choose **Exact** or **Regex**, fill in both names and press **Add rule**. While you type, the lines below the form show what the rule would change.

### Exact

Replaces one complete name.

| Field | Name | Replace with |
| --- | --- | --- |
| System | `CVRS` | `Cedar Valley Regional` |

### Regex

Replaces every name that fits a pattern. This helps when you changed the style of many names at once.

| Field | Pattern | Replace with | Example |
| --- | --- | --- | --- |
| Department | `Cedar (?://\|Co\. -) (.+)` | `Cedar County - \1` | `Cedar // Fire/EMS` and `Cedar Co. - Fire/EMS` become `Cedar County - Fire/EMS` |
| Department | `District (\d+) // (.+)` | `District \1 - \2` | `District 3 // North` becomes `District 3 - North` |
| Channel | `(.+?) Maint[ae]n[ae]nce` | `\1 Maintenance` | `Road Maintenence` becomes `Road Maintenance` |
| Channel | `(.+) Disp\.?` | `\1 Dispatch` | `Fire Disp.` becomes `Fire Dispatch` |
| System | `(.+?) +\(old\)` | `\1` | `Marinas (old)` becomes `Marinas` |

The parts you need most:

| Write | To match |
| --- | --- |
| `.+` | any text |
| `\d+` | a number |
| `(...)` | text to reuse as `\1`, `\2` and so on, in order |
| `(?:a\|b)` | either `a` or `b`, without a number for reuse |
| `x?` | an optional `x` |
| `\.` `\(` `\)` | a real dot or bracket |

These are [Python regular expressions](https://docs.python.org/3/library/re.html).

> [!NOTE]
> In the tables above, `|` may appear as `\|` if you read this file as plain text. Type it without the backslash.

## How rules behave

- A rule must match the **whole** name. `Fire` does not change `Fire Dispatch`.
- Upper and lower case do not matter when matching.
- Rules run from top to bottom, each on the result of the ones before it. **Move up** and **Move down** change the order.
- A rule for a field applies everywhere. A channel rule changes that channel name on every system.
- Rules also apply to recordings you scan later.
- Double-click a rule to edit it, then press **Update rule**.
- The **Recordings** column shows how many recordings a rule renames. At 0, the rule matches nothing, or an earlier rule already did the work.

Merging systems also merges their talkgroups and radios: talkgroup 4101 on `CVRS` and on `Cedar Valley Regional` becomes one talkgroup. Two systems that are really different can use the same IDs, so merge systems only when they are the same one.

## Where rules are saved

In `sdsorter_name_rules.json`, [beside the index](TROUBLESHOOTING.md#where-sdsorter-keeps-its-files). You can copy this file to another computer. The rules in it are applied at the next Analyze.

```json
[
  {
    "field": "system",
    "pattern": "CVRS",
    "replacement": "Cedar Valley Regional",
    "is_regex": false
  }
]
```

In this file, each backslash of a pattern is written twice: `"District (\\d+) // (.+)"`.

If the file is damaged, Analyze stops with a message instead of silently undoing your merges. Fix the file, or delete it to start without rules.
