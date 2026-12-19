# SPDX-License-Identifier: GPL-3.0-or-later
"""
Audio loudness peaks for Auto-Generate.

Gameplay and live-reaction videos often have their best moments where the
audio suddenly gets loud (a shout, cheering, an explosion) while the words
alone say little. This module decodes the source's audio once with ffmpeg,
measures short-term loudness, and reports spikes that stand well above the
surrounding level. Nothing here calls a model or leaves the machine.

Prints stay ASCII: this runs inside the scoring subprocess whose stdout is a
Windows cp1252 pipe.
"""
import json
import os
import subprocess
import tempfile

import numpy as np

PEAKS_FILENAME = "audio_peaks.json"
# Bump when detection settings or output meaning change, so caches miss.
DETECTOR_VERSION = "2"

SAMPLE_RATE = 8000          # plenty for loudness; keeps decoding cheap
FRAME_SECONDS = 0.25        # loudness resolution
SHORT_TERM_SECONDS = 1.0    # smoothing for "how loud right now"
BASELINE_SECONDS = 30.0     # rolling median for "how loud it usually is here"
SILENCE_DB = -50.0          # below this nothing counts as a reaction
MIN_EXCESS_DB = 6.0         # a spike must be at least this much above its baseline
MIN_Z = 3.0                 # ...and this unusual for the recording
STRENGTH_FULL_DB = 18.0     # excess that counts as a full-strength (1.0) peak
MERGE_GAP_SECONDS = 1.0     # spikes closer than this are one event
MIN_SEPARATION_SECONDS = 3.0
MAX_PEAKS = 200


def frame_loudness_db(samples, frame_size):
    """RMS level in dBFS for each whole frame of int16 samples."""
    usable = len(samples) // frame_size * frame_size
    if usable == 0:
        return np.zeros(0)
    frames = samples[:usable].astype(np.float64).reshape(-1, frame_size) / 32768.0
    rms = np.sqrt(np.mean(frames * frames, axis=1))
    return 20.0 * np.log10(rms + 1e-10)


def decode_loudness(source_path, ffmpeg="ffmpeg", timeout=None):
    """
    Stream mono PCM from ffmpeg and return per-frame loudness (dBFS).
    Streaming keeps memory flat for multi-hour recordings.
    """
    frame_size = int(SAMPLE_RATE * FRAME_SECONDS)
    chunk_bytes = frame_size * 2 * 400  # 100 s of audio per read
    cmd = [ffmpeg, "-nostdin", "-v", "error", "-i", str(source_path), "-vn", "-ac", "1",
           "-ar", str(SAMPLE_RATE), "-f", "s16le", "-acodec", "pcm_s16le", "-"]
    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    levels, leftover = [], b""
    # stderr goes to a file so a chatty ffmpeg can never fill a pipe and stall.
    with tempfile.TemporaryFile() as errors, \
            subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=errors, **kwargs) as process:
        try:
            while True:
                chunk = process.stdout.read(chunk_bytes)
                if not chunk:
                    break
                data = leftover + chunk
                usable = len(data) // (frame_size * 2) * (frame_size * 2)
                leftover = data[usable:]
                if usable:
                    levels.append(frame_loudness_db(np.frombuffer(data[:usable], dtype="<i2"), frame_size))
            code = process.wait(timeout=timeout)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        errors.seek(0)
        stderr = errors.read().decode("utf-8", "replace")
    if code != 0:
        raise RuntimeError(f"ffmpeg could not decode audio ({stderr.strip()[-200:]})")
    return np.concatenate(levels) if levels else np.zeros(0)


def _moving_average(values, width):
    if width <= 1 or len(values) == 0:
        return values.copy()
    kernel = np.ones(width) / width
    padded = np.pad(values, (width // 2, width - 1 - width // 2), mode="edge")
    return np.convolve(padded, kernel, mode="valid")


def _rolling_median(values, width):
    """
    Centred rolling median. Windows at the start and end shrink to the frames
    that exist: repeating the edge frame instead would let a quiet first or
    last frame (a fade-in, digital silence) fill half the window, drag the
    baseline down and make ordinary audio there look like a huge spike.
    """
    values = np.asarray(values, dtype=np.float64)
    if len(values) == 0:
        return values.copy()
    width = max(1, min(width, len(values)))
    padded = np.pad(values, (width // 2, width - 1 - width // 2), constant_values=np.nan)
    windows = np.lib.stride_tricks.sliding_window_view(padded, width)
    # Median of a coarser grid is plenty for a 30 s baseline and much cheaper.
    # The grid step is at most half the window, so every window keeps real frames.
    step = max(1, width // 15)
    return np.nanmedian(windows[:, ::step], axis=1)


def detect_peaks(loudness_db, frame_seconds=FRAME_SECONDS):
    """
    Find loudness spikes. Returns [{time, start, end, strength, excess_db}],
    sorted by time, where strength is 0-1 (1 = STRENGTH_FULL_DB above baseline).
    """
    loudness = np.asarray(loudness_db, dtype=np.float64)
    if loudness.size < 4:
        return []
    short = _moving_average(loudness, max(1, round(SHORT_TERM_SECONDS / frame_seconds)))
    baseline = _rolling_median(short, max(3, round(BASELINE_SECONDS / frame_seconds)))
    excess = short - baseline
    audible = short > SILENCE_DB
    if not audible.any():
        return []
    spread = np.median(np.abs(excess[audible] - np.median(excess[audible]))) * 1.4826
    z = excess / max(spread, 1.0)  # 1 dB floor keeps flat audio from looking spiky
    hot = audible & (excess >= MIN_EXCESS_DB) & (z >= MIN_Z)
    events, current = [], None
    gap_frames = round(MERGE_GAP_SECONDS / frame_seconds)
    for index in np.flatnonzero(hot):
        if current and index - current[1] <= gap_frames:
            current[1] = index
        else:
            if current:
                events.append(current)
            current = [index, index]
    if current:
        events.append(current)
    peaks = []
    for first, last in events:
        span = excess[first:last + 1]
        top = first + int(np.argmax(span))
        peak_excess = float(excess[top])
        peaks.append({
            "time": round((top + 0.5) * frame_seconds, 2),
            "start": round(first * frame_seconds, 2),
            "end": round((last + 1) * frame_seconds, 2),
            "strength": round(min(1.0, peak_excess / STRENGTH_FULL_DB), 3),
            "excess_db": round(peak_excess, 1),
        })
    kept = []
    for peak in sorted(peaks, key=lambda p: -p["strength"]):
        if len(kept) >= MAX_PEAKS:
            break
        if all(abs(peak["time"] - other["time"]) >= MIN_SEPARATION_SECONDS for other in kept):
            kept.append(peak)
    return sorted(kept, key=lambda p: p["time"])


def _fingerprint(source_path):
    info = os.stat(source_path)
    return {"path": os.path.abspath(source_path), "size": info.st_size,
            "mtime_ns": info.st_mtime_ns, "detector": DETECTOR_VERSION}


def load_or_detect(source_path, cache_dir, ffmpeg=None):
    """Peaks for a source, reusing <cache_dir>/audio_peaks.json when it still matches."""
    ffmpeg = ffmpeg or os.getenv("FFMPEG_PATH", "ffmpeg")
    fingerprint = _fingerprint(source_path)
    cache_path = os.path.join(cache_dir, PEAKS_FILENAME)
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("source") == fingerprint and isinstance(cached.get("peaks"), list):
            return cached["peaks"]
    except (OSError, ValueError, AttributeError):
        pass
    peaks = detect_peaks(decode_loudness(source_path, ffmpeg))
    os.makedirs(cache_dir, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", delete=False, dir=cache_dir,
                                         prefix=".audio-peaks-", suffix=".tmp") as f:
            temporary = f.name
            json.dump({"source": fingerprint, "peaks": peaks}, f)
        os.replace(temporary, cache_path)
    except OSError:
        pass  # A cache write failure only costs a re-decode next time.
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return peaks
