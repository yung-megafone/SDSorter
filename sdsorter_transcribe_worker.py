"""
Speech recognition process, started by sdsorter_transcripts.py.

Runs in its own environment, so it must not import other SDSorter modules.
Reads one JSON object per line, with a path and a prompt, and answers each with
one JSON line. Recordings are only read.
"""

import json
import os
import sys
import wave

MODEL_REPOSITORY = "deepdml/faster-whisper-large-v3-turbo-ct2"
MODEL_REVISION = "4df90f75321148c3a29a9e2351b7ddf8f5b115a8"
SAMPLE_RATE = 16000  # What Whisper expects.
LANGUAGE = "en"

# The model needs about 2 GB. Stopping early is better than a full memory,
# which makes Linux close other programs.
MEGABYTES_TO_START = 3000
MEGABYTES_TO_CONTINUE = 700


def read_free_megabytes():
    """Return the available memory, or None where Linux does not tell."""
    try:
        with open("/proc/meminfo") as meminfo:
            for line in meminfo:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) // 1024
    except OSError:
        pass
    return None


def is_memory_low(minimum_megabytes):
    free_megabytes = read_free_megabytes()
    return free_megabytes is not None and free_megabytes < minimum_megabytes


def yield_to_other_programs():
    """Run at low priority, and be the first to go if memory runs out."""
    try:
        with open("/proc/self/oom_score_adj", "w") as score:
            score.write("1000")
    except OSError:
        pass
    if hasattr(os, "nice"):
        os.nice(10)


def load_audio(path):
    """Read a 16-bit WAV file as mono samples at SAMPLE_RATE."""
    import numpy

    with wave.open(path, "rb") as recording:
        if recording.getsampwidth() != 2:
            raise ValueError("Not a 16-bit recording")
        rate, channels = recording.getframerate(), recording.getnchannels()
        raw = recording.readframes(recording.getnframes())
    raw = raw[:len(raw) - len(raw) % (2 * channels)]  # The file may be cut short.
    samples = numpy.frombuffer(raw, "<i2").reshape(-1, channels).mean(axis=1) / 32768
    if not len(samples):
        raise ValueError("No audio")
    length = round(len(samples) * SAMPLE_RATE / rate)
    spectrum = numpy.fft.rfft(samples)
    resampled = numpy.fft.irfft(spectrum[:length // 2 + 1], length) * (length / len(samples))
    return resampled.astype("float32")


def transcribe(model, audio, prompt=""):
    segments, _info = model.transcribe(
        audio, language=LANGUAGE, beam_size=5, condition_on_previous_text=False,
        without_timestamps=True, initial_prompt=prompt or None,
    )
    segments = list(segments)
    text = " ".join(segment.text.strip() for segment in segments).strip()
    return text, min((segment.avg_logprob for segment in segments), default=0.0)


def load_model(folder):
    """Return (model, device), using the processor if there is no usable NVIDIA card."""
    import ctranslate2
    import numpy
    from faster_whisper import WhisperModel

    if ctranslate2.get_cuda_device_count():
        try:
            model = WhisperModel(folder, device="cuda", compute_type="float16")
            transcribe(model, numpy.zeros(SAMPLE_RATE, "float32"))  # Loads the libraries.
            return model, "cuda"
        except (RuntimeError, ValueError) as card_error:
            print(f"Cannot use the NVIDIA card: {card_error}", file=sys.stderr, flush=True)
    threads = max(1, (os.cpu_count() or 2) // 2)
    return WhisperModel(folder, device="cpu", compute_type="int8", cpu_threads=threads), "cpu"


def download_model(folder):
    from huggingface_hub import snapshot_download

    snapshot_download(
        MODEL_REPOSITORY, revision=MODEL_REVISION, local_dir=folder, token=False,
        allow_patterns=["*.json", "model.bin", "vocabulary.*"],
    )


def main():
    if sys.argv[1] == "--download":
        download_model(sys.argv[2])
        return

    # Libraries may print; keep that away from the answers.
    answers = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)

    def answer(**values):
        answers.write(json.dumps(values) + "\n")
        answers.flush()

    yield_to_other_programs()
    if is_memory_low(MEGABYTES_TO_START):
        answer(fatal="Not enough free memory. Close some programs and try again.")
        return
    model, device = load_model(sys.argv[1])
    answer(device=device)
    for line in sys.stdin:
        if is_memory_low(MEGABYTES_TO_CONTINUE):
            answer(fatal="Stopped because memory is almost full. Finished work is saved.")
            return
        request = json.loads(line)
        try:
            audio = load_audio(request["path"])
        except (OSError, EOFError, ValueError, wave.Error) as file_error:
            answer(error=str(file_error))
            continue
        text, confidence = transcribe(model, audio, request["prompt"])
        answer(text=text, confidence=confidence)


if __name__ == "__main__":
    main()
