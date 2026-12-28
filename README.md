<p align="center">
  <img src="media/sdsorter_logo1.png" alt="SDSorter" width="300"/>
</p>

<p align="center">
  <a href="https://github.com/yung-megafone/SDSorter/releases"><img src="https://img.shields.io/badge/release-v0.4.2-2b5797?style=for-the-badge" alt="Release v0.4.2" /></a>
  <a href="docs/GETTING_STARTED.md"><img src="https://img.shields.io/badge/platform-Windows_%7C_Linux-555?style=for-the-badge" alt="Platform: Windows and Linux" /></a>
  <a href="CONTRIBUTING.md"><img src="https://img.shields.io/badge/python-3.8+-3776AB?logo=python&logoColor=white&style=for-the-badge" alt="Python 3.8 or later" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache_2.0-2e8b57?style=for-the-badge" alt="License: Apache 2.0" /></a>
</p>

<p align="center">
  <b>Scanner Recordings Sorter for the SDS100/200 (and beyond)</b><br>
  Created by <i>yung-megafone</i>
</p>

---

Uniden SDS scanners fill SD cards with **thousands of WAV files**, and every one of them records who talked, where and when. SDSorter files them into `YYYY/MM/DD` folders, then shows you what is in them:

- **When is this talkgroup used?** "Heard on 49 of 70 covered days, mostly 06:00-09:00 and 14:00-16:00"
- **Who is on it?** Every radio heard on it, and every other talkgroup those radios use
- **What did they say?** Double-click to play any recording

Everything stays on your computer.

![The Explore tab showing when a talkgroup is used](docs/images/explore-talkgroup.png)

<p align="center"><i>All names and IDs in the screenshots are made up.</i></p>

## Start here

| You want to | Read |
| --- | --- |
| Go from an SD card to exploring your recordings | **[Getting started](docs/GETTING_STARTED.md)** |
| Look up a tab, button or column | **[User manual](docs/USER_MANUAL.md)** |
| Merge renamed or misspelled systems, departments and channels | [Merging names](docs/NAMES.md) |
| Know what the numbers mean, and what they do not | [How it works](docs/HOW_IT_WORKS.md) |
| Fix a problem, or move or reset the index | [Troubleshooting](docs/TROUBLESHOOTING.md) |
| Read Uniden's WAV metadata in your own program | [WAV format](docs/WAV_FORMAT.md) |
| See what changed | [Changelog](CHANGELOG.md) |
| Run the tests or change the code | [Contributing](CONTRIBUTING.md) |

## Install

> [!IMPORTANT]
> The v0.4.2 downloads do **not** have the Explore tab, the index or name merging yet, and their **move mode can lose recordings that share a filename**. Run from source to get the current version.

**From source.** Needs Python 3.8 or later with tkinter. The two packages are optional: without them you get a plain interface and no Analyze charts.

```bash
git clone https://github.com/yung-megafone/SDSorter.git
cd SDSorter
pip install customtkinter matplotlib
python sdsorter.py
```

**Windows downloads.** The [v0.4.2 release](https://github.com/yung-megafone/SDSorter/releases/tag/v0.4.2) has an installer (`SDSorter_Setup_v0.4.2.exe`) and a portable version (`SDSorter_Portable_v0.4.2.zip`).

## What it does

### Sort

- Files recordings into `YYYY/MM/DD` by the date in the filename
- **Never overwrites.** Identical files count as already sorted, and different files with the same name are saved as `name_1.wav`, `name_2.wav`
- Copies unless you choose to move, with a dry run to check first

### Analyze

- Reads talkgroups, radio IDs, systems and channels from the scanner's own metadata, in decimal or hex
- Remembers what it has read, so later scans read only new or changed files. Tried with an archive of 1.36 million files
- Counts a recording once, even if you have several copies
- Exports CSV and JSON, and draws charts

### Explore

- Usual hours, bursts, airtime, a weekday and hour heatmap and a daily timeline for every talkgroup and radio
- Click from a talkgroup to its radios, and from a radio to its talkgroups
- Filter by system, department, dates or text, and export any table to CSV
- Merge names that changed or were misspelled, with exact or regex rules and suggestions. Your recordings are never changed

![The talkgroups one radio was heard on](docs/images/explore-radio.png)

## Roadmap

- Sorting into channel or department folders
- Config profiles
- Improved UI scaling and polish

## Who is this for?

- SDS100/200 users overwhelmed with recordings
- Scanner hobbyists archiving long-term
- Data hoarders managing massive datasets
- Anyone who has ever said:

  > "I'll sort it later..."

## License

[Apache License 2.0](LICENSE). You may use, change and share SDSorter, also commercially, as long as you keep the copyright and license notices, pass on the [NOTICE](NOTICE) file that credits the author, and mark the files you changed.

The metadata offsets build on the work of the [Bearcatter](https://github.com/Bearcatter/bearcatter) project.

SDSorter is an independent project and is not affiliated with Uniden.

---

Built out of frustration, caffeine, and way too many files.
**yung-megafone**
