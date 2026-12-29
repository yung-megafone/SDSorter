# Contributing

Bug reports, fixes and recordings from other scanner models are welcome.

## Reporting a problem

[Open an issue](https://github.com/yung-megafone/SDSorter/issues) with:

- the SDSorter version (bottom right of the window) and your operating system
- what you did, what you expected and what happened
- the last entry in `sdsorter_errors.log`, if there is one ([where to find it](docs/TROUBLESHOOTING.md#where-sdsorter-keeps-its-files))

> [!IMPORTANT]
> Logs and screenshots can show folder names, talkgroups and radio IDs, and recordings contain the audio itself. Check them before posting: issues are public.

## Setting up

```bash
git clone https://github.com/yung-megafone/SDSorter.git
cd SDSorter
pip install customtkinter matplotlib   # both optional
python sdsorter.py
```

To keep a development copy away from your real index and settings, set `SDSORTER_DATA_DIR` to an empty folder first.

## Running the tests

```bash
python -m unittest
```

The tests create small synthetic WAV files, so you need no recordings. Tests that open a window are skipped when there is no display.

One more test reads 944 real recordings from the Bearcatter project. To include it:

```bash
git clone https://github.com/Bearcatter/bearcatter.git ../bearcatter
SDSORTER_FIXTURES=../bearcatter/wavparse/fixtures python -m unittest
```

In PowerShell, set the variable first: `$env:SDSORTER_FIXTURES = "..\bearcatter\wavparse\fixtures"`.

## How the code is organized

| File | Contents |
| --- | --- |
| `sdsorter.py` | The window, sorting, the Analyze tab and its exports |
| `sdsorter_index.py` | Reading WAV metadata, the SQLite index and scanning |
| `sdsorter_queries.py` | Everything Explore asks the index |
| `sdsorter_activity.py` | Usual hours and bursts, as pure functions |
| `sdsorter_explorer.py` | The Explore tab |
| `sdsorter_names.py` | Name rules and suggestions |
| `sdsorter_names_dialog.py` | The Names window |
| `sdsorter_transcripts.py` | Storing transcripts, and the job that makes them |
| `sdsorter_transcribe_worker.py` | The speech model's own process. Runs in a separate environment, so it imports nothing from SDSorter |
| `tests/` | The tests, and `wav_builder.py`, which makes synthetic recordings |

[How it works](docs/HOW_IT_WORKS.md) and [WAV format](docs/WAV_FORMAT.md) explain the ideas behind them.

## Ground rules for changes

- **Never put a recording at risk.** Indexing and exploring only read recordings. Sorting never overwrites, and deletes a source only when an identical copy is in place.
- Keep the app working without CustomTkinter and Matplotlib. The index, queries and calculations use only the standard library.
- Keep slow work off the window's thread, and keep it cancellable.
- Add a test for each bug fix or new behavior.
- Never commit recordings, indexes, logs or settings.

By contributing, you agree that your contribution is licensed under the [Apache License 2.0](LICENSE).
