# Changelog

Newest first. Dates are YYYY-MM-DD.

## Unreleased

In the source code, but not yet in a packaged download.

### Added

- **Explore tab.** Open a talkgroup to see when it is used and which radios use it, or a radio to see every talkgroup it was heard on. Includes usual hours in words, bursts, a weekday and hour heatmap, a daily timeline, airtime, filters, playback and CSV export.
- **Recording index.** Analyze remembers what it has read, so later scans read only new or changed files. Copies of a recording count once, and the history of deleted files is kept.
- **Transcribe.** Turn the recordings of a talkgroup or radio into text on your own computer, then find recordings by what was said. It can be stopped at any time and continues where it left off. Needs a one-time download, and an NVIDIA card to be fast. A word list for each system improves names and jargon, and finished transcripts can be redone with it.
- **Names.** Exact or regex rules merge renamed or misspelled systems, departments and channels, with a live preview and suggestions. Rules change only the index and can be undone.
- Talkgroup and radio IDs in Analyze, read from the scanner's own metadata, in decimal or hex. The number behind a named radio is read too.
- A year selector for the daily heatmap.
- `talkgroups.csv` and `skipped_files.csv` in the Analyze export.
- `SDSORTER_DATA_DIR`, to choose where the index, settings and log are kept.
- Automated tests and a documentation set.

### Changed

- Repeaters that share a talkgroup ID are listed separately, by frequency, on systems the scanner calls "OneFrequency" (DMR, P25 and NXDN). Unnamed ones show the name of their site.
- An existing index is updated the first time this version opens it. Older versions cannot open it afterwards.
- The index, settings and log are kept in your application data folder, or beside the program for the portable build. Old settings are imported.
- `uids.csv` now has System, UID, Name and Count columns.
- The "Top Comments / Groups" chart is now "Top Talkgroups".
- The license is now Apache-2.0. Copies of v0.4.2 and earlier stay under the MIT license they were offered under.

### Fixed

- **Sorting could lose recordings.** Two different files with the same name ended up as one, and in move mode the other was gone. Identical files now count as already sorted, and different ones are saved as `name_1.wav`, `name_2.wav` and so on.
- Move mode deletes a source only after a byte-for-byte match when it has to copy the file, or when an identical file is already in place.
- Leaving a folder field empty shows an error. Previously, a sort used the folder the program was started from.
- Dry runs no longer create folders, and they report name collisions.
- The daily heatmap adds up the same date in different years instead of showing only one of them.
- The README no longer describes command-line options that do not exist.

## v0.4.2 (2026-03-20)

First packaged release, with a Windows installer, a portable build and the source.

- Graphical interface for sorting, with progress, files per second and elapsed time
- Analysis with CSV export and charts
- General stability improvements for large datasets

## v0.1.0 (2025-09-22)

First version: a command-line sorter into `YYYY/MM/DD` folders. The command line was replaced by the graphical interface in v0.4.
