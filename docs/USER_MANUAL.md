# User manual

SDSorter has three tabs: [Sort](#sort), [Analyze](#analyze) and [Explore](#explore). The version number at the bottom right opens a window that shows which optional packages were found.

This manual describes the current source code. The v0.4.2 downloads do not have the Explore tab. The recordings, names and IDs in the pictures are made up.

## Sort

Puts recordings into `YYYY/MM/DD` folders.

![The Sort tab](images/sort.png)

| Control | What it does |
| --- | --- |
| Source Folder | Where the recordings are. Folders inside it are included |
| Destination Folder | Where the `YYYY/MM/DD` folders are made |
| Move instead of copy | Removes each recording from the source once it is in the destination |
| Dry run | Checks everything and reports the result without writing anything |
| Mark destination read-only | Write-protects each newly sorted file |
| Skip errors and continue | On: an unusable file is logged and the sort goes on. Off: the first error stops the sort |
| Date Source | `filename` uses the date in the name. `mtime` uses the file's modification time, for files without a date in the name |
| Cancel | Stops after the current file. Files already sorted stay sorted |
| Save Log | Saves the log below as a text file |

Only `.wav` files are sorted.

The result line counts:

- **files**: files processed
- **already sorted**: an identical file was already in place
- **renamed**: a different file already had that name, so this one was saved as `name_1.wav`, `name_2.wav` and so on
- **errors**: files that could not be sorted, each with a reason in the log

SDSorter never overwrites a file. When it has to copy a file to move it, or finds an identical one already in place, it compares the two byte for byte before removing the source.

## Analyze

Reads the information the scanner stored in each recording, updates the index and summarizes the folder. Recordings are only read, never changed.

![The Analyze tab](images/analyze.png)

| Control | What it does |
| --- | --- |
| Audio Folder | The folder to scan. Folders inside it are included |
| Analyze | Scans the folder and shows the summary |
| Cancel | Stops the scan. What was read so far is kept, so the next scan continues from there |
| Export CSV | Saves the results as files in a folder you choose |
| Show Charts | Opens the charts. Needs Matplotlib |

The summary starts with:

| Line | Meaning |
| --- | --- |
| Total WAV files found | Files in the folder, including copies |
| Successfully parsed | Files that could be used |
| Skipped / failed | Files that could not, with the reason for the first 20 |
| Unique recordings | Recordings after counting copies once |
| New since last scan | Recordings that were not in the index before |
| Files newly missing | Files seen in an earlier scan that are gone now |

Below that are the most common talkgroups, channels and other values. "Region" here is what the scanner calls a department.

Analyze covers **only the chosen folder**. Explore covers **everything ever scanned**.

### Charts

![The chart window](images/charts.png)

**Heatmap year** switches the daily heatmap between one year and all years added together. **Save PNG** saves the charts as a picture.

### Exported files

| File | Contents |
| --- | --- |
| `talkgroups.csv` | System, TGID or frequency, channel name, recordings |
| `uids.csv` | System, radio ID, radio name, recordings |
| `systems.csv`, `regions.csv`, `channels.csv` | Recordings per system, department and channel name |
| `sources.csv` | Recordings per tone, NAC or color code |
| `comments.csv` | Recordings per comment field, which is usually empty |
| `hourly_activity.csv`, `daily_activity.csv` | Recordings per hour of the day, and per date |
| `skipped_files.csv` | Every skipped file, with the reason |
| `summary.txt`, `summary.json` | The totals, and in the JSON file nearly everything above |

An export replaces files with these names in the folder you choose.

## Explore

Shows when talkgroups and radios are heard, and how they are connected. Run Analyze at least once first.

![A talkgroup in the Explore tab](images/explore-talkgroup.png)

### Filters

| Control | What it does |
| --- | --- |
| System, Department | Limits everything to one system or department |
| From, To | Limits everything to these dates, written as `2026-03-02`. Both days are included. Press Enter to apply |
| Search | Narrows the list on the left as you type |
| Said | Shows only recordings in which these words were said. See [Transcripts](#transcripts) |
| Reset | Clears all filters |
| Names... | Merges different spellings. See [Merging names](NAMES.md) |

Search matches part of a name or ID. It also follows connections: a complete radio ID in the talkgroup list finds the talkgroups that radio was heard on, and a complete TGID in the radio list finds the radios heard on it. Search in decimal even if your scanner shows hex.

### The list

**Talkgroups** and **Radios** switch the list. Click a column title to sort, and click again to reverse. Drag the bar between the two halves to see more columns.

| Column | Meaning |
| --- | --- |
| Name / Radio | The usual recent name of the talkgroup, or the radio's ID and its name if it has one |
| TGID / freq. | The talkgroup ID, or the frequency of a conventional channel. Both, as in `1 @ 463.5750 MHz`, for [repeaters that can share an ID](HOW_IT_WORKS.md#what-counts-as-one-talkgroup-or-radio) |
| System | The same ID on two systems is two entries |
| Recordings | Number of recordings, with copies counted once |
| Airtime | Total length of those recordings |
| Per day | Airtime divided by the days it was heard on |
| Radios / Talkgroups | How many different radios, or talkgroups, were heard with it |
| Days | Days with at least one recording |
| Last heard | Start of the latest recording |

"(no number)" after a radio means the recording holds only its name.

### The details

Click a row to open it. The lines at the top give the first and last time heard, the totals, the usual hours and, for talkgroups, the bursts. Rest the pointer on them for a note about how reliable they are. [How it works](HOW_IT_WORKS.md) has the full explanation.

**Activity** shows recordings by weekday and hour, and recordings per day. Point at a cell or bar to see its number.

**Radios** (for a talkgroup) or **Talkgroups** (for a radio) lists what it was heard with. **Share** is the part of this radio's recordings that were on that talkgroup. Double-click a row to open it. **Back** and **Forward** work as in a web browser.

![The talkgroups one radio was heard on](images/explore-radio.png)

**Recordings** lists the recordings, newest first, 200 at a time. **Load more** adds the next 200.

![The recordings of one talkgroup](images/explore-recordings.png)

- Double-click a recording to play it in your usual player.
- Right-click it for **Play** and **Show in folder**.
- "(missing)" means the file was gone at the last scan. Its history still counts.

### Transcripts

**Transcribe** turns the speech on the open talkgroup or radio into text, newest recordings first. The text appears in the **Transcript** column of the **Recordings** tab as it is made. Select a row to read all of it, and double-click to hear the recording.

- The first time, it offers to download the speech model and its software: about 4 GB with an NVIDIA card, 2 GB without. This needs Python 3.11 or later.
- It works in the background. You can keep exploring, or press **Stop**. Finished recordings are saved at once and never done again.
- The From, To and Department filters apply. Set them to transcribe only part of a busy talkgroup.
- Recordings under 1 second are left out, because the model mostly makes up text for them.
- "(?)" marks text that is probably wrong. "(no speech found)" means just that.

**Words...** makes the text better. Enter names, places and jargon that are said on the system, separated by commas, such as `cereal, dock door, air handler`. The model then prefers them over words that sound alike.

- There is one list for each system, of up to 500 characters. The words it gets wrong most often help most.
- **Save** uses the list for new transcripts.
- **Save and redo** also redoes finished transcripts of the open talkgroup or radio, within the filters, if they were made with a different list. The new text replaces the old. After **Stop**, press it again to continue.

**Said** finds recordings by their text, everywhere in Explore. `air handler` finds those words next to each other, in any case. The last word may be unfinished. The lists, totals and charts then count only matching recordings, and recordings that have not been transcribed are never found.

> [!IMPORTANT]
> Transcripts contain mistakes, above all in names, addresses, plates and numbers. Listen to the recording before relying on one. They can also hold private or medical details, so check exports before sharing them.

### Export

There are two **Export CSV** buttons. The left one saves the list. The right one saves the open table, and is off on the Activity tab. Exporting recordings saves all of them, not only those loaded so far. Lengths and airtime are saved in seconds.

## Names

![The Names window](images/names.png)

The window has three parts: your rules, a form to add or change one, and suggestions. Nothing changes until you press **Save and apply**. [Merging names](NAMES.md) explains it with examples.
