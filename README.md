<p align="center">
  <img src="media/sdsorter_logo1.png" alt="SDSorter" width="300"/>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/version-v0.4.2-blue" />
  <img src="https://img.shields.io/badge/platform-Windows%20%7C%20Linux-lightgrey" />
  <img src="https://img.shields.io/badge/license-MIT-green" />
</p>

<p align="center">
  <b>Scanner Recordings Sorter for the SDS100/200 (and beyond)</b><br>
  Created by <i>yung-megafone</i>
</p>

---

## Overview

Uniden SDS radios (and similar systems) generate **thousands of WAV files rapidly**.  
Managing them manually becomes unmanageable — Explorer slows down, SD cards fill, and archives turn into chaos.

**SDSorter automates that process.**

Point it at your ingest folder or SD card, and it organizes recordings into:

```

YYYY/MM/DD/

````

Now with a **full GUI, real-time metrics, and dataset analysis tools** — built for handling *hundreds of thousands to millions of files.*

---

## Features

### Core Sorting
- **Streaming**: Works through folders without loading the whole file list
- **Safe by default**: Copies unless you choose to move
- **Never overwrites**: Identical files count as already sorted. Different files with the same name are saved as `name_1.wav`, `name_2.wav` and so on
- **Dry run**: Preview the result, including name collisions, without changing anything
- **Scanner-native support**: SDS100/200 naming (`YYYY-MM-DD_hh-mm-ss.wav`)

### GUI
- Modern interface with a plain tkinter fallback
- Real-time progress + stats
- One-click folder selection
- Built-in log viewer
- Safe job cancellation

### Live Metrics
- Files processed
- Files/sec (true rate)
- Elapsed time
- Stable UI (no shifting elements)

### Analysis Mode
- Scan datasets without modifying files
- Remembers what it has read, so later scans only read new or changed files
- Counts a recording once, even if copies exist in several folders
- Reads talkgroup IDs and radio IDs, in decimal or hex
- Generate insights:
  - File counts
  - Time distribution
  - Density patterns
- Export CSV
- Built-in charts, with a heatmap for one year or all years

### Explorer
- Click a talkgroup to see when it is used and which radios use it
- Click a radio to see every talkgroup it was heard on
- Usual hours in words, such as "Heard on 12 of 30 covered days, mostly 06:00-09:00"
- Bursts: how many on a typical active day, and how far apart
- Heatmap, daily timeline and recordings for each, with double-click playback
- Filter by system, department, dates or text; export any table to CSV
- Merge renamed or misspelled systems, departments and channels with **Names...**

#### Merging names

Rules rename things in the index only; recordings are never changed, and removing a rule brings the old names back. A rule is either exact (`SC21` to `STARCOM21`) or a regular expression that must match the whole name:

| Pattern | Replace with | Result |
| --- | --- | --- |
| `ISP Troop (\d+) // (.+)` | `ISP Troop \1 - \2` | `ISP Troop 3 // Chicago` becomes `ISP Troop 3 - Chicago` |

SDSorter also suggests merges, based on shared talkgroups and similar spelling. Nothing is merged until you accept it. Rules are saved in `sdsorter_name_rules.json` in the data folder and also apply to later scans.

### Reliability
- Handles **millions of files**
- Avoids:
  - Explorer slowdowns
  - UI freezing
  - Memory spikes
- Continues past errors

---

## Installation / Usage

### Windows (Recommended)

**Installer**
- Download: `SDSorter_Setup_v0.4.2.exe`
- Standard install

**Portable**
- Download: `SDSorter_Portable_v0.4.2.zip`
- Extract and run `SDSorter.exe`

---

### Cross-Platform (Python)

Requires Python 3.8+ with tkinter. CustomTkinter and Matplotlib are optional: without them you get a plain interface and no chart window.

```bash
pip install customtkinter matplotlib
```

Run:

```bash
python sdsorter.py
```

There is currently no command-line mode.

---

## Where data is stored

The index, settings and error log are kept in:

| Version | Folder |
| --- | --- |
| Windows installer | `%LOCALAPPDATA%\SDSorter` |
| Windows portable | Beside `SDSorter.exe` |
| Linux | `~/.local/share/SDSorter` |
| macOS | `~/Library/Application Support/SDSorter` |

Set `SDSORTER_DATA_DIR` to use another folder. Settings from older versions are imported automatically. The index holds only metadata, never audio; deleting it loses the history of recordings whose files are gone.

---

## Tests

```bash
python -m unittest
```

To include the real-recording test, set `SDSORTER_FIXTURES` to the `wavparse/fixtures` folder of a [Bearcatter](https://github.com/Bearcatter/bearcatter) clone.

---

## Who is this for?

* SDS100/200 users overwhelmed with recordings
* SDR / scanner hobbyists archiving long-term
* Data hoarders managing massive datasets
* Anyone who’s ever said:

  > “I’ll sort it later…”

---

## Roadmap

* Channel / department-aware sorting
* Config profiles
* Improved UI scaling + polish

---

## Author

Built out of frustration, caffeine, and way too many files
**yung-megafone**

---

## License

MIT — free to use, modify, and improve
