"""Propose audio alignment anchors between a full-length and an edited WAV.

Run ``python -m webtools.tools.mv_audio_sync SOURCE.wav TARGET.wav``.
The files are read-only. The resulting sections describe candidate window
matches, with source time equal to target time plus the reported offset.
Inspect the boundaries between sections before applying cuts to a timeline.
"""

import argparse
import json
import sys
import wave

import numpy as np


_RATE = 1000
_MAX_SECONDS = 480
_WINDOW = 1500
_STEP = 2000
_QUIET_RMS = 0.002
_MIN_SCORE = 0.75
_MIN_MARGIN = 0.06
_DISTINCT_LAG = 80
_SECTION_TOLERANCE = 20


def _read(path):
    """Average PCM in fixed one-millisecond buckets, with one second read at a time."""
    with wave.open(str(path), "rb") as stream:
        channels, width, rate, frames = (stream.getnchannels(), stream.getsampwidth(),
                                          stream.getframerate(), stream.getnframes())
        if channels not in (1, 2) or width != 2 or stream.getcomptype() != "NONE" or not 4000 <= rate <= 192000:
            raise ValueError("Use a 16-bit PCM mono or stereo WAV at 4–192 kHz.")
        if frames * _RATE < _WINDOW * rate or frames > _MAX_SECONDS * rate:
            raise ValueError("Use WAV inputs from 1.5 seconds through 8 minutes.")

        samples = np.empty(frames * _RATE // rate, dtype=np.float64)
        edges = np.arange(_RATE + 1) * rate // _RATE
        cursor = 0
        for start in range(0, frames, rate):
            count = min(rate, frames - start)
            raw = stream.readframes(count)
            if len(raw) != count * channels * width:
                raise ValueError("The WAV PCM data ends before its declared duration.")
            mono = np.frombuffer(raw, dtype="<i2").reshape(count, channels).mean(axis=1)
            buckets = count * _RATE // rate
            if buckets:
                boundaries = edges[:buckets + 1]
                integrals = np.concatenate(([0.0], np.cumsum(mono)))
                samples[cursor:cursor + buckets] = np.diff(integrals[boundaries]) / np.diff(boundaries) / 32768
                cursor += buckets
        return samples, frames / rate


def _window_sums(signal):
    totals = np.concatenate(([0.0], np.cumsum(signal)))
    return totals[_WINDOW:] - totals[:-_WINDOW]


def _match_windows(source, target):
    """Find distinctive source lags using zero-mean, gain-normalized correlation."""
    fft_size = 1 << (len(source) + _WINDOW - 2).bit_length()
    source_spectrum = np.fft.rfft(source, fft_size)
    source_sums = _window_sums(source)
    source_energy = np.maximum(_window_sums(source * source) - source_sums**2 / _WINDOW, 0)
    source_norm = np.sqrt(source_energy)
    audible = source_energy >= _WINDOW * _QUIET_RMS**2
    for start in range(0, len(target) - _WINDOW + 1, _STEP):
        window = target[start:start + _WINDOW]
        centered = window - window.mean()
        target_norm = np.linalg.norm(centered)
        if target_norm < _QUIET_RMS * np.sqrt(_WINDOW):
            yield start, "quiet", None, None
            continue

        spectrum = np.fft.rfft(centered, fft_size)
        similarity = np.fft.irfft(source_spectrum * spectrum.conj(), fft_size)[:len(source_norm)]
        np.divide(similarity, source_norm * target_norm, out=similarity, where=audible)
        similarity[~audible] = -np.inf
        best = int(np.argmax(similarity))
        score = float(similarity[best])
        if score < _MIN_SCORE:
            yield start, "no-match", None, None
            continue

        competing = max(np.max(similarity[:max(0, best - _DISTINCT_LAG)], initial=-np.inf),
                        np.max(similarity[best + _DISTINCT_LAG + 1:], initial=-np.inf))
        if score - competing < _MIN_MARGIN:
            yield start, "ambiguous", None, None
            continue
        yield start, "matched", best, round(min(score, 1.0), 4)


def _groups(windows):
    """Break offset groups at uncertain windows and at source edits."""
    groups = []
    current = None
    for target, status, source, score in windows:
        if status != "matched":
            current = None
            continue
        offset = source - target
        if current is None or abs(offset - current[0][1]) > _SECTION_TOLERANCE:
            current = []
            groups.append(current)
        current.append((target, offset))
    return [{"firstTargetAnchor": (group[0][0] + _WINDOW / 2) / _RATE,
             "lastTargetAnchor": (group[-1][0] + _WINDOW / 2) / _RATE,
             "sourceOffset": float(np.median([offset for _, offset in group])) / _RATE,
             "anchorCount": len(group)} for group in groups]


def compare(source_path, target_path):
    source, source_duration = _read(source_path)
    target, target_duration = _read(target_path)
    windows = list(_match_windows(source, target))
    return {"format": "mv-audio-sync/1", "sourceDuration": source_duration, "targetDuration": target_duration,
            "windowSeconds": _WINDOW / _RATE,
            "windows": [{"target": (target_start + _WINDOW / 2) / _RATE, "status": status,
                         **({"source": (source_start + _WINDOW / 2) / _RATE, "correlation": score}
                            if status == "matched" else {})}
                        for target_start, status, source_start, score in windows],
            "sections": _groups(windows)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("source", help="Full-length 16-bit PCM WAV")
    parser.add_argument("target", help="Edited 16-bit PCM WAV")
    args = parser.parse_args(argv)
    try:
        result = compare(args.source, args.target)
    except (OSError, ValueError, EOFError, wave.Error) as error:
        parser.exit(2, f"{parser.prog}: {error}\n")
    json.dump(result, sys.stdout, indent=2, allow_nan=False)
    print()


if __name__ == "__main__":
    main()
