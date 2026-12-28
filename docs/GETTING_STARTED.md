# Getting started

From an SD card full of recordings to exploring them.

## 1. Install

The Explore tab, the index and name merging are **not in the v0.4.2 downloads**. Until the next release, run SDSorter from source to follow this whole guide. With v0.4.2 you can sort and analyze, but see the warning in step 3.

**From source (Windows, Linux, macOS).** You need Python 3.8 or later with tkinter.

```bash
git clone https://github.com/yung-megafone/SDSorter.git
cd SDSorter
pip install customtkinter matplotlib
python sdsorter.py
```

CustomTkinter gives the dark interface shown in these pages and Matplotlib draws the Analyze charts. Both are optional. On Linux, tkinter is often a separate package: `python3-tkinter` on Fedora, `python3-tk` on Debian and Ubuntu.

**Windows downloads.** Get the installer or the portable zip from [Releases](https://github.com/yung-megafone/SDSorter/releases).

SDSorter is developed and tested on Linux with Python 3.14. macOS has not been tested.

## 2. Find your recordings

Connect the scanner in mass storage mode, or put its SD card in a reader. SDSorter searches every folder below the one you choose, so pick the folder that holds your recordings or anything above it.

It expects the scanner's own filenames, which hold the start time: `2026-03-02_08-00-15.wav`.

## 3. Sort them

> [!WARNING]
> v0.4.2 can lose recordings when two different files have the same name. Use **copy**, not move, with that version. This is fixed in the source.

![The Sort tab after a finished sort](images/sort.png)

1. On the **Sort** tab, choose the card as **Source Folder** and your archive as **Destination Folder**.
2. Tick **Dry run** and press **Start Sorting**. Nothing is written. The last line shows how many files would be renamed and how many errors there are.
3. Untick **Dry run** and press **Start Sorting** again.

Your recordings are now in folders such as `2026/03/02/`. The originals are still on the card, because SDSorter copies unless you tick **Move instead of copy**.

You can sort the same card again later. Files already in the archive count as "already sorted" and are not copied twice.

## 4. Analyze them

1. On the **Analyze** tab, choose your archive as **Audio Folder**.
2. Press **Analyze**.

This reads the information the scanner stored in each file and remembers it in an index. The first scan of a big archive takes a while. Later scans read only new and changed files, so run Analyze again whenever you have added recordings.

## 5. Explore

Open the **Explore** tab and click a talkgroup.

![The Explore tab showing when the School Buses talkgroup is used](images/explore-talkgroup.png)

At the top you can read when it is usually heard. The **Radios** tab lists who was on it. Double-click a radio to see every other talkgroup it was heard on, and use **Back** to return.

## 6. Clean up the names

If you renamed something in your scanner's programming, old and new recordings show up as two systems or departments. Press **Names...** to merge them. See [Merging names](NAMES.md).

## Next

- [User manual](USER_MANUAL.md): every tab and button
- [How it works](HOW_IT_WORKS.md): what the numbers mean, and what they do not
- [Troubleshooting](TROUBLESHOOTING.md)
