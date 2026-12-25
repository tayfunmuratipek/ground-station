"""Continuous CW demodulation with recording-wide Morse timing."""

import numpy as np

from scipy.signal import butter, sosfilt, stft
from scipy.ndimage import (
    median_filter,
    gaussian_filter1d,
    uniform_filter1d,
    percentile_filter,
)

from app.cw_recovery import MORSE

VERSION = "0.1.0"
MAX_DURATION = 1200
BLOCK_SECONDS = 10
ENVELOPE_RATE = 200


def carrier_track(iq, rate, center_hz=0.0, search_hz=3000):
    """Estimate residual carrier without allocating a full-pass STFT."""

    times = []
    frequencies = []
    contrasts = []

    block_size = rate * BLOCK_SECONDS
    nfft = 4096
    window = 1024
    overlap = 896

    for start in range(0, len(iq), block_size):
        block = iq[start:start + block_size]

        if len(block) < window:
            continue

        f, t, z = stft(
            block,
            fs=rate,
            nperseg=window,
            noverlap=overlap,
            nfft=nfft,
            return_onesided=False,
        )

        band = np.abs(f - center_hz) <= min(
            search_hz, rate * 0.4
        )

        if not band.any():
            continue

        selected = f[band]
        power = np.abs(z[band]) ** 2

        peak = np.argmax(power, axis=0)

        contrast = 10 * np.log10(
            (power.max(axis=0) + 1e-20)
            / (np.median(power, axis=0) + 1e-20)
        )

        times.extend(t + start / rate)
        frequencies.extend(selected[peak])
        contrasts.extend(contrast)

    if not times:
        return None

    times = np.asarray(times)
    frequencies = np.asarray(frequencies)
    contrasts = np.asarray(contrasts)

    order = np.argsort(times)

    times = times[order]
    frequencies = frequencies[order]
    contrasts = contrasts[order]

    reliable = contrasts >= 13

    if reliable.sum() < 12:
        return None

    observed = frequencies[reliable]

    reference = float(np.median(observed))

    reliable &= np.abs(frequencies - reference) <= 375

    if reliable.sum() < 12:
        return None

    t = times[reliable]
    f = frequencies[reliable]

    t, indices = np.unique(t, return_index=True)
    f = f[indices]

    if len(t) < 2:
        return None

    f = median_filter(f, size=9)
    f = gaussian_filter1d(f, sigma=4)

    return t, f


def demodulate(iq, rate, track, bandwidth=100):
    """Maintain oscillator phase and filter state across blocks."""

    times, frequencies = track

    sos = butter(
        4,
        bandwidth / 2,
        fs=rate,
        output="sos",
    )

    state = np.zeros(
        (len(sos), 2),
        dtype=np.complex128,
    )

    output = np.empty(len(iq), dtype=np.complex64)

    phase = 0.0
    block_size = rate * BLOCK_SECONDS

    for start in range(0, len(iq), block_size):
        block = iq[start:start + block_size]

        seconds = (
            start + np.arange(len(block))
        ) / rate

        frequency = np.interp(
            seconds, times, frequencies
        )

        phases = phase + (
            2 * np.pi * np.cumsum(frequency) / rate
        )

        phase = float(phases[-1] % (2 * np.pi))

        tuned = block * np.exp(-1j * phases)

        filtered, state = sosfilt(
            sos, tuned, zi=state
        )

        output[start:start + len(block)] = filtered

    return output


def envelope_from_baseband(baseband, rate):
    """Produce one uninterrupted low-rate power envelope."""

    width = max(1, round(rate / ENVELOPE_RATE))
    count = len(baseband) // width

    if not count:
        return np.empty(0), rate / width

    power = np.abs(
        baseband[:count * width]
    ) ** 2

    envelope = power.reshape(count, width).mean(axis=1)

    envelope = uniform_filter1d(
        envelope,
        size=max(1, round(0.015 * rate / width)),
    )

    return envelope, rate / width


def extract_pulses(envelope, rate, threshold=3.0):
    """Detect keyed intervals across the entire recording."""

    if len(envelope) < rate * 2:
        return []

    window = max(3, int(rate * 4))

    floor = percentile_filter(
        envelope,
        percentile=20,
        size=window,
        mode="nearest",
    )

    minimum = max(
        float(np.percentile(envelope, 10)),
        float(np.max(envelope)) * 1e-7,
        1e-20,
    )

    floor = np.maximum(floor, minimum)

    # Require both local noise contrast and recording-wide
    # evidence of a keyed carrier.
    reference = float(np.percentile(envelope, 95))

    minimum_signal = reference * 0.025

    active = envelope > np.maximum(
        floor * threshold,
        minimum_signal,
    )

    active = uniform_filter1d(
        active.astype(np.float32),
        size=max(1, round(rate * 0.015)),
    ) >= 0.5

    edges = np.flatnonzero(
        np.diff(np.r_[False, active, False])
    )

    return [
        (float(a / rate), float(b / rate))
        for a, b in edges.reshape(-1, 2)
        if b - a >= rate * 0.025
    ]


def estimate_dot(pulses):
    if len(pulses) < 12:
        return None

    durations = np.asarray([
        end - start
        for start, end in pulses
    ])

    dots = np.arange(0.025, 0.241, 0.001)

    ratios = durations[:, None] / dots

    errors = np.minimum(
        np.abs(ratios - 1),
        np.abs(ratios - 3),
    )

    scores = np.mean(errors < 0.35, axis=0)

    # Prefer the smallest timing error among equally
    # supported dot durations.
    losses = np.mean(
        np.minimum(errors, 0.35),
        axis=0,
    )

    best = max(
        range(len(dots)),
        key=lambda i: (scores[i], -losses[i]),
    )

    if scores[best] < 0.75:
        return None

    return float(dots[best]), float(scores[best])


def decode_pulses(pulses, dot):
    """Decode all pulses in chronological order."""

    characters = []
    groups = []

    current = ""
    char_start = None
    char_end = None

    def flush():
        nonlocal current, char_start, char_end

        if current:
            characters.append({
                "character": MORSE.get(current, "?"),
                "morse": current,
                "start_seconds": char_start,
                "end_seconds": char_end,
            })

            groups.append(current)

        current = ""
        char_start = None
        char_end = None

    for index, (start, end) in enumerate(pulses):

        if index:
            gap = start - pulses[index - 1][1]

            if gap >= 2 * dot:
                flush()

                if gap >= 5 * dot:
                    characters.append({
                        "character": " ",
                        "morse": "/",
                        "start_seconds": pulses[index - 1][1],
                        "end_seconds": start,
                    })

                    groups.append("/")

        if char_start is None:
            char_start = start

        char_end = end

        ratio = (end - start) / dot

        if 0.65 <= ratio <= 1.35:
            current += "."
        elif 2.65 <= ratio <= 3.35:
            current += "-"
        else:
            current += "?"

    flush()

    return {
        "text": "".join(
            item["character"] for item in characters
        ),
        "morse": " ".join(groups),
        "characters": characters,
    }


def select_continuous_candidate(results):
    """Measure agreement without discarding any decoded text."""

    if not results:
        return None

    def supporting_candidates(candidate):
        tolerance = max(
            0.1,
            2.4 / candidate["wpm"],
        )

        return [
            other for other in results
            if other["text"] == candidate["text"]
            and other["morse"] == candidate["morse"]
            and other["pulse_count"] == candidate["pulse_count"]
            and abs(
                other["start_seconds"]
                - candidate["start_seconds"]
            ) <= tolerance
            and abs(
                other["end_seconds"]
                - candidate["end_seconds"]
            ) <= tolerance
            and abs(
                other["wpm"] - candidate["wpm"]
            ) <= candidate["wpm"] * 0.10
            and other["timing"] >= 0.75
        ]

    def variants(candidates):
        return {
            (item["bandwidth_hz"], item["threshold"])
            for item in candidates
        }

    def rank(candidate):
        support = supporting_candidates(candidate)
        count = len(variants(support))

        return (
            candidate["pulse_count"],
            count >= 3,
            count,
            candidate["score"],
            len(candidate["text"].replace("?", "")),
        )

    best = dict(max(results, key=rank))

    support = supporting_candidates(best)
    parameters = variants(support)

    best.update({
        "support_count": len(parameters),
        "parameter_variants": len(parameters),
        "agreement_scope": "complete_recording",
        "agreement_parameters": [
            {
                "bandwidth_hz": bandwidth,
                "threshold": threshold,
            }
            for bandwidth, threshold in sorted(parameters)
        ],
        "agreement_candidate_count": len(results),
        "agreement_sufficient": (
            len(parameters) >= 3
            and "?" not in best["text"]
            and best["timing"] >= 0.75
            and best["validity"] == 1.0
        ),
    })

    return best


def recover_continuous(iq, rate):
    iq = np.asarray(iq, dtype=np.complex64)

    if (
        iq.ndim != 1
        or not 4000 <= rate <= 48000
        or not rate * 2 <= len(iq) <= rate * MAX_DURATION
        or not np.isfinite(iq).all()
    ):
        return None

    track = carrier_track(iq, rate)

    if track is None:
        return None

    results = []

    for bandwidth in (70, 100, 150):

        baseband = demodulate(
            iq, rate, track, bandwidth
        )

        envelope, envelope_rate = envelope_from_baseband(
            baseband, rate
        )

        del baseband

        for threshold in (2.5, 3.0, 4.0):

            pulses = extract_pulses(
                envelope,
                envelope_rate,
                threshold,
            )

            estimate = estimate_dot(pulses)

            if estimate is None:
                continue

            dot, timing = estimate

            result = decode_pulses(pulses, dot)

            text = result["text"]
            chars = text.replace(" ", "")

            if len(chars) < 5:
                continue

            validity = sum(
                c != "?" for c in chars
            ) / len(chars)

            result.update({
                "timing": timing,
                "validity": validity,
                "score": timing * validity,
                "wpm": 1.2 / dot,
                "bandwidth_hz": bandwidth,
                "threshold": threshold,
                "pulse_count": len(pulses),
                "start_seconds": pulses[0][0],
                "end_seconds": pulses[-1][1],
            })

            results.append(result)

    if not results:
        return None

    best = select_continuous_candidate(results)

    best.update({
        "decoder_version": VERSION,
        "recovery_method": "continuous_carrier",
        "recording_duration_seconds": len(iq) / rate,
        "tracking_times": track[0].tolist(),
        "tracking_frequencies": track[1].tolist(),
        "verified": False,
        "partial": True,
    })

    return best


def recovered_continuous_audio(iq, rate, result):
    """Render the complete received recording as 700 Hz CW audio."""

    track = (
        np.asarray(result["tracking_times"]),
        np.asarray(result["tracking_frequencies"]),
    )

    baseband = demodulate(
        iq, rate, track, result["bandwidth_hz"]
    )

    audio = np.empty(len(baseband), dtype=np.float32)

    block_size = rate * BLOCK_SECONDS

    for start in range(0, len(baseband), block_size):
        block = baseband[start:start + block_size]

        seconds = (
            start + np.arange(len(block))
        ) / rate

        audio[start:start + len(block)] = np.real(
            block * np.exp(2j * np.pi * 700 * seconds)
        )

    scale = max(
        float(np.percentile(np.abs(audio), 99.9)),
        1e-20,
    )

    return np.clip(
        audio / scale * 28000,
        -32767,
        32767,
    ).astype("<i2")


def trim_continuous_audio(audio, rate, result, padding=2.0):
    """Remove only leading and trailing non-Morse audio."""
    from math import floor, ceil, isfinite

    duration = len(audio) / rate

    try:
        start = float(result["start_seconds"])
        end = float(result["end_seconds"])

        if (
            not isfinite(start)
            or not isfinite(end)
            or not 0 <= start < end <= duration
        ):
            raise ValueError("Invalid Morse boundaries")

        first = max(0, floor((start - padding) * rate))
        last = min(len(audio), ceil((end + padding) * rate))

    except (KeyError, TypeError, ValueError, OverflowError):
        first = 0
        last = len(audio)

    return audio[first:last], {
        "audio_start_seconds": first / rate,
        "audio_end_seconds": last / rate,
        "audio_duration_seconds": (last - first) / rate,
        "audio_trimmed": first > 0 or last < len(audio),
    }
