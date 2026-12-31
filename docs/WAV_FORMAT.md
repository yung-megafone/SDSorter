# WAV format

How Uniden scanners store talkgroups, radio IDs and names in their recordings. This page is for programmers. You do not need it to use SDSorter.

## Sources, and how sure this is

The offsets come from `wavparse` in [Bearcatter](https://github.com/Bearcatter/bearcatter) (MIT License). They were checked against its 944 sample recordings and a large archive from an SDS100. The number at offset 812, hex IDs and the special cases below were worked out from those files.

This is not official documentation. Other models or firmware versions may differ, and the product name in the file does not help: recordings from an SDS100 also say `BCDx36HP`.

## Layout

A normal RIFF/WAVE file, 16-bit mono at 8 kHz, with these chunks:

| Chunk | Size | Contents |
| --- | --- | --- |
| `LIST` | 572 | Names, as standard `INFO` tags |
| `unid` | 2048 | Uniden's own block |
| `fmt ` | 16 | Standard audio format |
| `data` | varies | Audio |

Walk through the chunks instead of relying on fixed file positions. The `data` size can run past the end of the file, so limit it to what is there.

The filename holds the **start** time, in the scanner's local time: `YYYY-MM-DD_hh-mm-ss.wav`.

## `LIST` / `INFO`

Text ends at the first NUL byte. What follows can be left over from an earlier recording: ignore it.

| Tag | Contents |
| --- | --- |
| `IART` | System name |
| `IGNR` | Department name |
| `INAM` | Channel name |
| `ISBJ` | Favorites list name |
| `ISRC` | Tone, NAC or color code, such as `NAC:141h` or `CTCSS:131.8Hz` |
| `ITCH` | A radio: `UID:705010`, or its name |
| `ICRD` | **Closing** time, `YYYYMMDDHHMMSS` |
| `ICMT` | Described as TGID or frequency, but empty in all 944 samples |

## `unid`

Offsets count from the start of the chunk's data. The end is not included.

| Offset | Contents |
| --- | --- |
| 65-130 | System block, separated by NUL. The 4th field is the system type |
| 195-260 | Channel block, separated by NUL. The 3rd field is the TGID, or the frequency in Hz on a conventional channel |
| 260-325 | Site block. The 1st field is the site name |
| 608-673 | `TGID:4101`. The best source for the talkgroup |
| 676-680 | Frequency as packed BCD, in units of 100 Hz: `08 52 23 75` is 852.2375 MHz |
| 707-718 | A second radio: `UID:705010`, or its name |
| 812-816 | The number of that second radio, as a big-endian integer, or 0 |

The blocks have a fixed size, so a long name can cut off the fields after it.

## Special cases

**Hex.** If the scanner is set to show IDs in hex, they are stored that way, with an `h` at the end: `TGID:1005h` is 4101.

**IDs are text.** EDACS talkgroups look like `02-063`.

**Named radios.** A programmed name replaces the whole `UID:...` text. The number at offset 812 is still there in most files, and belongs to the radio in the field at **707**, not the one in `ITCH`.

**Two radios.** `ITCH` and the field at 707 can hold different radios. If one holds a name and the other a number, they are two radios, not the name and number of one. Which one spoke first is unknown.

**UID 0** means that no radio was detected.

**No TGID.** Conventional recordings have none. The channel block can also hold `ALL` or `Off`, which are not talkgroups.

**Quick search.** Some recordings have the frequency only in the channel name, such as `152.945000MHz`.

**Wrong names.** A few recordings carry the name of the channel the scanner was on before. The TGID is more reliable than the name.

**Damaged system block.** In some files it holds random bytes. Check the system type before using it.

**Files without audio.** Some files have all the metadata but a `data` chunk of 0 bytes. Others end in `.wav` but are not RIFF files at all.

## Reference code

`read_recording_metadata()` in [`sdsorter_index.py`](../sdsorter_index.py) implements all of this with only the Python standard library.
