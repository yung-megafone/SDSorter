# SDSorter Explorer: build spec

Target repo: `yung-megafone/SDSorter`, written against commit `4002521` (v0.4.2).

## Goal

Make the analysis explorable:

- Click a **talkgroup**: see when it is used and which radios use it.
- Click a **radio ID**: see every talkgroup it has appeared on and its usual hours.
- Make intermittent channels easy to understand: how often, on which days, how long between bursts.

## Working rules

- Work on a feature branch, one phase per commit or small group of commits. Do not push unless asked.
- Commits are authored by the repo owner alone. No `Co-Authored-By` trailer and no "generated with" line.
- Match the existing style: descriptive names, background threads, queue-based GUI updates, cancel support.
- Keep `python sdsorter.py` as the entry point and keep it PyInstaller-friendly.
- Keep the plain tkinter fallback working when CustomTkinter is missing.
- Standard library only for new backend code. Matplotlib stays optional.
- Never write to, rename or delete a recording while indexing or exploring.

## Where things stand

Everything is in `sdsorter.py` (2,033 lines). `run_analysis_operation` adds each metadata field to its own `Counter`, so the link between a radio, a talkgroup and a time is lost. Results go into a text box.

### Bugs to fix

| Bug | Evidence |
|---|---|
| Sorting overwrites on name collision. In move mode a recording is lost for good. | Two source files with the same name in different folders, move mode: reported 2 processed, 0 errors, 1 file left. |
| The heatmap overwrites instead of adding the same date across years. | 100 recordings on 2025-03-01 plus 5 on 2026-03-01 displays 5. |
| Analysis never shows talkgroup IDs. | It reads only `LIST/INFO`. The TGID is in the `unid` chunk (below). |
| The README documents a CLI, `--workers`, `--logfile` and more. | `main()` only opens the GUI. There is no argument parsing or multi-threaded copying. |

## WAV metadata

Offsets come from the MIT-licensed Go parser [Bearcatter/bearcatter](https://github.com/Bearcatter/bearcatter), package `wavparse`. They were checked against its 944 fixture recordings (June 2020; three trunked systems plus a few conventional and hotspot recordings).

**Limit of that check:** every fixture says `BCDx36HP`, and SDS models may write the same product string, so the scanner model is unknown. Validate on real SDS100 files in Phase 0.

Chunk order in every fixture: `LIST` (572 bytes), `unid` (2048), `fmt ` (16), `data`. Walk the chunks; do not hardcode file positions.

### LIST/INFO

Values end at the first NUL. Bytes after it can be left over from an earlier recording, so ignore them.

| Tag | Meaning | Notes |
|---|---|---|
| `IART` | System | |
| `IGNR` | Department | The current UI calls this "Region" |
| `INAM` | Channel name | Not unique. "Police Dispatch" covers 6 TGIDs on one fixture system |
| `ICMT` | Documented as TGID/frequency | **Empty in all 944 fixtures.** Fallback only |
| `ISRC` | Tone, NAC or color code | e.g. `NAC:842h 842h`, `CTCSS:131.8Hz` |
| `ITCH` | Unit ID | e.g. `UID:7576` |
| `ICRD` | Closing time, `YYYYMMDDHHMMSS` | The filename holds the **start** time |
| `ISBJ` | Favorites list name | |

### `unid` chunk (offsets from the start of chunk data)

| Offset | Content |
|---|---|
| 65-130 | System block. NUL-separated; 4th field is system type |
| 195-260 | Channel block. 3rd field is TGID, or frequency in Hz if conventional |
| 260-325 | Site block. 1st field is site name |
| 608-673 | `TGID:...` text. **Primary TGID source** |
| 676-680 | Frequency as packed BCD: `08 52 23 75` is 852.2375 MHz |
| 707-718 | `UID:...` text. Second unit ID |
| 812-816 | Number of the second unit ID, big-endian, also when it is named. Can be 0 |

### Rules that follow

- **TGIDs are text.** EDACS uses forms like `02-063`. Never store them as integers.
- **IDs can be hex.** The scanner writes `TGID:2328h` or `UID:1D0F02h` when set to hex display. Convert these to decimal text (`9000`, `1904386`) so one talkgroup or radio has one key.
- **Use the metadata TGID first,** then the channel block, then `ICMT`. Blocks are fixed-size, so later fields can be cut off by long names.
- **Conventional recordings have no TGID.** Key them by frequency.
- **A file can name two radios.** `ITCH` and the `unid` UID differ in 250 of 944 fixtures. Store both. Which one spoke first is unverified, and a file may hold more speakers than its header lists.
- **Named radios lose their number in the text, but not in the file.** Confirmed on the owner's files: the name replaces `UID:...` in either unit ID field. Bytes 812-815 of `unid` still hold the number of the radio in the `unid` UID field (big-endian), or 0. Owner's decision: key named radios by that number and show the name beside it. If it is 0, store the name as an alias. A name in one field and a number in the other are two radios, never linked.
- **The channel name is sometimes wrong.** A few recordings carry the name of the previous channel. Use the most common recent name for a talkgroup, not the latest one.
- **Treat UID 0 as "not detected".**
- **Key everything by system.** Talkgroup = (system, TGID). Radio = (system, UID or alias).
- **Duration** = data bytes / byte rate, with data bytes capped at what is really in the file. Three fixtures have a `data` size running past the end of file.

### Reference parser

The version in use is `sdsorter_index.py`, which also reads the number at offset 812.

```python
import os
import re
import struct


def text(raw):
    return raw.split(b"\0", 1)[0].decode("utf-8", errors="replace").strip()


def strip_prefix(value, prefix):
    return value[len(prefix):].strip() if value.startswith(prefix) else ""


def normalize_id(value):
    """Convert hex IDs such as '2328h' to decimal text; leave other forms alone."""
    if re.fullmatch(r"[0-9A-Fa-f]+h", value):
        return str(int(value[:-1], 16))
    return value


def parse_radio(raw):
    """Return (uid, alias) for one unit ID field. At most one is non-empty."""
    if not raw.startswith("UID:"):
        return "", raw
    uid = normalize_id(strip_prefix(raw, "UID:"))
    if uid.isdigit():
        return (str(int(uid)) if int(uid) else ""), ""
    return "", raw if uid else ""


def read_recording(path):
    info, unid = {}, b""
    byte_rate = data_bytes = 0
    file_size = os.path.getsize(path)
    with open(path, "rb") as handle:
        header = handle.read(12)
        if header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            return None
        while True:
            chunk = handle.read(8)
            if len(chunk) < 8:
                break
            chunk_id, size = chunk[:4], struct.unpack("<I", chunk[4:])[0]
            start = handle.tell()
            available = max(0, min(size, file_size - start))
            if chunk_id == b"LIST":
                body = handle.read(available)
                pos = 4
                while body[:4] == b"INFO" and pos + 8 <= len(body):
                    length = struct.unpack("<I", body[pos + 4:pos + 8])[0]
                    tag = body[pos:pos + 4].decode("latin-1")
                    info[tag] = text(body[pos + 8:pos + 8 + length])
                    pos += 8 + length + (length & 1)
            elif chunk_id == b"unid":
                unid = handle.read(available)
            elif chunk_id == b"fmt ":
                body = handle.read(available)
                if len(body) >= 12:
                    byte_rate = struct.unpack("<I", body[8:12])[0]
            elif chunk_id == b"data":
                data_bytes = available
            handle.seek(start + size + (size & 1))

    channel = unid[195:260].split(b"\n")[0].split(b"\0")
    channel_id = channel[2].decode("latin-1").strip() if len(channel) > 2 else ""
    system = unid[65:130].split(b"\0")
    system_type = system[3].decode("latin-1").strip() if len(system) > 3 else ""
    if not re.fullmatch(r"[A-Za-z][\w +./-]{2,}", system_type, re.ASCII):
        system_type = ""  # garbled block
    named_frequency = re.fullmatch(r"(\d+\.\d+) ?MHz", info.get("INAM", ""))
    conventional = system_type.lower() == "conventional" or bool(named_frequency)

    tgid = normalize_id(strip_prefix(text(unid[608:673]), "TGID:"))
    if not tgid and not conventional:
        for candidate in (channel_id, strip_prefix(info.get("ICMT", ""), "TGID:")):
            candidate = normalize_id(candidate)
            if re.fullmatch(r"\d+(-\d+)*", candidate):  # rejects "ALL", "Off"
                tgid = candidate
                break

    bcd = unid[676:680].hex()
    frequency_hz = int(bcd) * 100 if bcd.isdigit() and int(bcd) else None
    if frequency_hz is None and conventional and channel_id.isdigit():
        frequency_hz = int(channel_id)
    if frequency_hz is None and named_frequency:
        frequency_hz = round(float(named_frequency.group(1)) * 1_000_000)

    radios = [parse_radio(info.get("ITCH", "")), parse_radio(text(unid[707:718]))]
    uids = {uid for uid, _ in radios if uid}
    aliases = {alias for _, alias in radios if alias}

    return {
        "system": info.get("IART", ""), "department": info.get("IGNR", ""),
        "channel": info.get("INAM", ""), "favorites": info.get("ISBJ", ""),
        "tone_nac": info.get("ISRC", ""), "site": text(unid[260:325]),
        "system_type": system_type, "tgid": tgid, "frequency_hz": frequency_hz,
        "uids": uids, "aliases": aliases,
        "duration": data_bytes / byte_rate if byte_rate else None,
    }
```

## Phase 0: check against real SDS100 files

Do this before building on the parser. Ask the owner for about 10 recordings:

- a trunked talkgroup with a name, and one without
- a radio that has a name programmed, and one that does not
- one conventional channel
- one with a back-and-forth between two radios

Print the parsed fields beside what the scanner shows on playback. Record any differences in this file and adjust the parser.

**Stop and report to the owner if the TGID or UID cannot be read reliably.**

## Phase 1: fix the bugs

1. **Collisions.** If the destination exists with identical content, count it as "already sorted"; in move mode, remove the source only after a byte-for-byte match. If content differs, save as `name_1.wav`, `name_2.wav` and so on. Never overwrite. Report both counts, and show them in dry runs.
2. **Date parsing.** Suffixed names must still sort and analyze correctly.
3. **Heatmap.** Add across years, or preferably add a year selector.
4. **README.** Remove the CLI claims. Restoring the CLI is a separate decision for the owner.

Done when tests cover: same name with same content, same name with different content, copy and move modes, and one date in two years.

## Phase 2: SQLite index

New module, e.g. `sdsorter_index.py`, with no GUI imports.

```sql
CREATE TABLE recordings (
  id INTEGER PRIMARY KEY,
  content_key TEXT NOT NULL UNIQUE,
  started_at TEXT NOT NULL,        -- local time, from filename
  day TEXT NOT NULL,               -- YYYY-MM-DD
  hour INTEGER NOT NULL,           -- 0-23
  weekday INTEGER NOT NULL,        -- 0 = Monday
  duration REAL,
  system TEXT NOT NULL, system_type TEXT, department TEXT,
  channel TEXT, site TEXT, favorites TEXT,
  tgid TEXT, frequency_hz INTEGER, tone_nac TEXT
);
CREATE TABLE files (
  path TEXT PRIMARY KEY,
  recording_id INTEGER NOT NULL REFERENCES recordings(id),
  size INTEGER NOT NULL, mtime_ns INTEGER NOT NULL,
  missing INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE recording_radios (
  recording_id INTEGER NOT NULL REFERENCES recordings(id),
  radio TEXT NOT NULL,             -- numeric UID, or alias
  is_alias INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (recording_id, radio, is_alias)
);
CREATE INDEX idx_rec_tg ON recordings(system, tgid, started_at);
CREATE INDEX idx_rec_freq ON recordings(system, frequency_hz, started_at);
CREATE INDEX idx_rec_time ON recordings(started_at);
CREATE INDEX idx_radio ON recording_radios(radio, recording_id);
CREATE INDEX idx_files_recording ON files(recording_id);
```

- **No double counting.** `content_key` is a hash of the start time, `LIST` bytes, `unid` bytes and data size. The same recording on the SD card and in the archive is one recording with two files.
- **Fast rescans.** Skip files whose path, size and mtime are unchanged.
- **History survives.** If a file disappears, mark it missing and keep the recording. Only mark files under the folder being scanned, and only after a complete, uncancelled scan of a readable folder. An unplugged SD card must not mark anything missing.
- **Safe to interrupt.** Commit in batches of about 1,000. Cancelling keeps finished work.
- **Threading.** One writer thread, WAL mode, and a separate read connection per thread. Never query on the GUI thread.
- **Schema version** in `PRAGMA user_version`.
- **Location.** Use the user's app-data folder. An installed copy may not be able to write beside its own executable. Keep the portable build's data beside the executable. The settings file has the same problem, so move it too and import the old one.
- **Errors.** Keep the path and reason for each skipped file, and show the count.

Existing charts and CSV exports should read from the index and be limited to the selected folder.

## Phase 3: Explorer tab

New module, e.g. `sdsorter_explorer.py`. Use `ttk.Treeview` for tables, since CustomTkinter has none; style it for dark mode.

**Filter bar:** system, date range, department, search box (name, TGID or UID), and a reset button. Filters apply to every view.

**Layout:** a list on the left with a Talkgroups / Radios switch, details on the right, and Back / Forward buttons.

| List | Columns (click to sort) |
|---|---|
| Talkgroups | Name, TGID or frequency, system, recordings, airtime, radios, days heard, last heard |
| Radios | UID or alias, system, recordings, talkgroups, days heard, last heard |

**Talkgroup details**

- First heard, last heard, recordings, total airtime, days heard out of days covered
- Usual hours, in words
- Hour by weekday heatmap
- Timeline of recordings per day
- Bursts: typical number per active day, typical gap between them
- Radios heard, with count and last heard. **Click one to open that radio**

**Radio details**

- The same summary, usual hours, heatmap and timeline
- Talkgroups seen on, with count, share of the radio's recordings, first and last heard. **Click one to open that talkgroup**

**Recordings:** both views list matching recordings, newest first, loaded in pages. Double-click plays the file in the system's default player; right-click shows it in its folder. Disable both for missing files.

Export the current table to CSV. Without matplotlib, draw the heatmap on a tkinter `Canvas` or show it as a table.

## Phase 4: activity calculations

Put these in pure functions with tests. Do not average clock times: the average of 23:00 and 01:00 is not noon.

**Coverage.** A day or hour counts as covered if the index holds any recording from any system in it. This is an estimate: silence can also mean the scanner was off, out of range, on another channel or avoiding that system. Say so in a tooltip. Never label a talkgroup "inactive"; say "not heard".

**Usual hours**

1. For each hour of the day: rate = days heard in that hour / days covered in that hour.
2. Need at least 5 covered days and 3 days heard. Otherwise show "Not enough data yet".
3. Keep hours heard on at least 2 days whose rate is at least half the peak rate.
4. Join neighboring hours, including across midnight.
5. Show it like: "Heard on 12 of 30 covered days, mostly 06:00-09:00".

**Bursts.** Start a new burst after 10 minutes without a recording on that talkgroup. Report the median gap between bursts, not the mean. Leave out gaps containing 60 minutes or more with no recordings from any system.

Keep the 5, 3, 2, 10 and 60 thresholds as named constants.

## Tests and acceptance

Small unit tests should build synthetic WAV files in code. For the real-file test, point an environment variable at a local clone of the Bearcatter fixtures (`wavparse/fixtures`) and skip it when unset. Do not commit the fixtures.

Expected from the 944 fixtures:

| Check | Value |
|---|---|
| Recordings with a TGID | 931 |
| Distinct talkgroups (system + TGID) | 44 |
| Distinct radios on those talkgroups (both UID fields) | 175 |
| Radios seen on more than one talkgroup | 13 |
| BART radio `16103` | 8 talkgroups, 11 recordings |
| Howard County TGID `10961` | 235 recordings |

Also confirm:

- [ ] Scanning the same folder twice adds no recordings
- [ ] Scanning a copy of the folder adds files, but no recordings
- [ ] Cancelling partway, then rescanning, gives the same totals as one full scan
- [ ] Usual hours are correct for activity from 22:00 to 02:00
- [ ] With 500,000 synthetic rows, the window stays responsive and details open in about a second
- [ ] The app starts with and without CustomTkinter and matplotlib

## Later, not now

- Radio aliases the owner can edit, and linking a named radio to its number
- Radios often heard close together on the same talkgroup
- Comparing two date ranges
- "New since last scan" for talkgroups and radios
- Sorting into system or department folders
