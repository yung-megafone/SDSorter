# Troubleshooting

## Where SDSorter keeps its files

| Version | Folder |
| --- | --- |
| From source on Linux | `~/.local/share/SDSorter` |
| From source on Windows, or installed | `%LOCALAPPDATA%\SDSorter` |
| From source on macOS | `~/Library/Application Support/SDSorter` |
| Windows portable | Beside `SDSorter.exe` |

v0.4.2 and earlier kept their settings and log beside the program instead.

| File | Contents |
| --- | --- |
| `sdsorter_index.db` | The index. While SDSorter runs, there can also be `-wal` and `-shm` files that belong to it |
| `sdsorter_transcripts.db` | Your [transcripts and word lists](USER_MANUAL.md#transcripts) |
| `transcription/` | The speech model and its software. Delete this folder to free the space; your transcripts stay |
| `sdsorter_name_rules.json` | Your [name rules](NAMES.md) |
| `sdsorter_settings.json` | The folders and options you last used |
| `sdsorter_errors.log` | Details of jobs that failed |

To use another folder, set the environment variable `SDSORTER_DATA_DIR` before starting SDSorter:

```bash
SDSORTER_DATA_DIR=/mnt/archive/sdsorter python sdsorter.py
```

```powershell
$env:SDSORTER_DATA_DIR = "D:\SDSorter"; python sdsorter.py
```

**To move or back up everything**, close SDSorter and copy the whole folder.

## Starting

**`No module named 'tkinter'`**: install it with your package manager: `python3-tkinter` on Fedora, `python3-tk` on Debian and Ubuntu.

**The window looks plain and light.** CustomTkinter is not installed for the Python you are using. Everything still works. To get the dark interface, run `python -m pip install customtkinter`.

**Show Charts says something is missing.** Run `python -m pip install matplotlib`. Explore draws its own charts and does not need it.

**There is no Explore tab.** You have v0.4.2 or older. For now, [run SDSorter from source](GETTING_STARTED.md#1-install).

## Sorting

**"No valid date found in filename"**: the name does not contain a date such as `2026-03-02_`. Set **Date Source** to `mtime` to use the modification time instead. That is only right if the files kept their original time when they were copied.

**Files were renamed to `_1`, `_2`.** Different recordings had the same name. Both are kept. This is normal, for example, with recordings from two scanners.

**Some files were not sorted.** Only `.wav` files are. For errors, the log gives the reason for each file.

**The sort stopped at the first problem.** Tick **Skip errors and continue**.

## Scanning

**Files were skipped.** The summary shows the first 20 with a reason, and **Export CSV** lists them all in `skipped_files.csv`.

| Reason | Meaning |
| --- | --- |
| Not a WAV file | The name ends in `.wav`, but the contents are something else, often a damaged or empty file |
| No start time in the filename | The name does not start like `2026-03-02_08-00-15` |
| Permission denied, or an input/output error | The computer could not read the file. Check permissions, or the card |

**"Scan was incomplete, so no files were marked missing"**: a folder could not be read. The log names it. Everything else was scanned normally.

**"No WAV files found"**: check the folder, and that the card is connected.

**"The index ... has version ..."**: the index was made by a newer SDSorter. Update SDSorter, or use another data folder.

**"The name rules in ... are not valid"**: the rules file is damaged. Fix it, or delete it to start without rules.

## Explore

**"Nothing indexed yet"**: run **Analyze** on your recordings first.

**New recordings do not show up.** Run **Analyze** again. Explore shows only what has been scanned.

**The same talkgroup is listed twice.** It was recorded under two system names. [Merge them](NAMES.md).

**One talkgroup ID is listed with several frequencies.** These are separate repeaters that use the same ID. See [How it works](HOW_IT_WORKS.md#what-counts-as-one-talkgroup-or-radio).

**A talkgroup has the wrong name.** The scanner stores the name of the previous channel in some recordings. SDSorter uses the most common recent name, so this mostly happens to talkgroups with very few recordings.

**A radio says "(no number)".** Those recordings hold only the name you programmed. The number was not in the file.

**Airtime looks too high.** It includes the pauses the scanner recorded. See [Airtime](HOW_IT_WORKS.md#airtime).

**The numbers differ from Analyze.** Analyze counts one folder as it is now. Explore counts everything ever scanned, including recordings whose files are gone.

## Transcribing

**The download or the speech model failed.** The reason is at the end of `transcription.log`, in the `transcription` folder of [SDSorter's folder](#where-sdsorter-keeps-its-files). Press **Transcribe** to try again.

**"Not enough free memory"**: close some programs, such as games and browsers. At least 3 GB must be free.

**"Slow without an NVIDIA card"**, but you have one: the card's driver may be missing or too old, or its memory is full. The log has the reason. If you added the card after the download, delete the `transcription` folder and download again.

## Missing files

**"File is missing"**: the file was moved, renamed or deleted, or its drive is not connected. If the drive was only disconnected, connect it and try again. If the entry says "(missing)", run Analyze again too.

**You moved your archive.** Run Analyze on the new location. SDSorter recognizes the recordings and counts nothing twice. If Explore still tries to open the old location, run Analyze once on a folder that contains both the old and the new one, so that the old files are marked as missing. If there is no such folder, for example after a change of drive letter, the only way is to [start over](#starting-over).

## Starting over

There is no button to remove one folder from the index. To start again from nothing:

1. Close SDSorter.
2. In [its folder](#where-sdsorter-keeps-its-files), delete `sdsorter_index.db`, and `sdsorter_index.db-wal` and `sdsorter_index.db-shm` if they are there.
3. Start SDSorter and run Analyze.

Your recordings, transcripts and name rules are not affected, but **the history of recordings whose files are gone is lost for good**. If you may want it back, rename the index instead of deleting it.

## Still stuck?

[Open an issue](https://github.com/yung-megafone/SDSorter/issues). [Contributing](../CONTRIBUTING.md#reporting-a-problem) lists what to include.
