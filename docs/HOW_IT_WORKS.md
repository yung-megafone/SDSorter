# How it works

What SDSorter counts, how it reaches its conclusions, and what the numbers cannot tell you.

## The index

Analyze keeps what it reads in a database, `sdsorter_index.db`. It holds the time, length, names, IDs and file locations of each recording, but **no audio**.

**Later scans are quick.** A file with the same path, size and modification time as last time is not read again. As an example, on one Linux computer a first scan of 1.36 million files took about 9 minutes, and the next one 24 seconds. That index is about 0.9 GB.

**Copies count once.** The same recording on the SD card and in your archive is one recording with two files. SDSorter recognizes it by its start time, metadata and audio length. It does not compare the audio itself.

**History survives.** When a file is gone, it is marked as missing, and the recording still counts in Explore. Files are marked only after a complete scan that could read every folder and found at least one WAV file, so an unplugged card does not make everything look missing.

**You can stop at any time.** Finished work is saved in batches of 1,000 files.

## What counts as one talkgroup or radio

- A **talkgroup** is a system plus a talkgroup ID. A conventional channel has no ID and is identified by its frequency.
- A **radio** is a system plus a radio ID. If your scanner shows a name you programmed, the ID is usually still in the file, so named and unnamed recordings of a radio end up together. Without the ID, the name is used.
- Hex IDs are converted to decimal, so changing that scanner setting does not split anything.
- A talkgroup's name is the most common one on its latest 50 named recordings. The newest name alone is not reliable, because the scanner sometimes stores the name of the channel it was on before.

A recording can name two radios. Both are counted. There may have been more speakers than the scanner stored.

## Airtime

Airtime is the total length of the recordings.

- It is recording time, not talking time: pauses the scanner recorded are included.
- A recording that names two radios counts in full for both, so airtime added up over radios can be more than the total.
- **Per day** is airtime divided by the days with at least one recording, not by all days.

## Covered days

Your scanner is not always on. To allow for that, SDSorter works with **covered** hours and days: those with at least one recording from any system.

> Heard on 49 of 70 covered days

means that something was recorded on 70 days, and this talkgroup on 49 of them.

This is an estimate. In a covered hour, the scanner may still have been out of range, on another channel, or avoiding that system. That is why SDSorter says "not heard" and never "inactive".

## Usual hours

> Heard on 49 of 70 covered days, mostly 06:00-09:00 and 14:00-16:00

1. For each hour of the day, SDSorter divides the days it was heard in that hour by the days that hour was covered. This way, an hour in which your scanner is often off is not treated as quiet.
2. It keeps the hours that were heard on at least 2 days and have at least half the rate of the best such hour.
3. Neighboring hours are joined, also across midnight: `22:00-02:00`.

| Text | Meaning |
| --- | --- |
| at all hours | Every hour of the day qualifies |
| at no regular hours | No hour was heard on 2 different days |
| Not enough data yet | Fewer than 5 covered days, or heard on fewer than 3 |

"Mostly" does not mean "only". The heatmap shows everything.

## Bursts

> Typically 3 bursts per active day, 44 min apart

A burst is a group of recordings close together, such as one incident or one conversation. A new burst starts after 10 minutes without a recording on that talkgroup.

Both numbers are medians, so one unusual day does not distort them. Gaps are left out if they contain an hour or more without a recording from any system, because the scanner was probably off.

## Changing the thresholds

The numbers above are named constants at the top of `sdsorter_activity.py`. There is no setting for them in the app.

## Privacy

SDSorter works only on your computer. It does not upload anything or check for updates. The index, exports and screenshots do show what you listened to, so think before you share them.
