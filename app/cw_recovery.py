"""Narrowband CW detection and conservative Morse recovery."""

from collections import Counter
from difflib import SequenceMatcher

import numpy as np
from scipy.signal import stft, find_peaks, butter, sosfiltfilt
from scipy.ndimage import median_filter, uniform_filter1d

VERSION = "0.2.0"

MORSE = dict(zip(
    ".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. "
    "-- -. --- .--. --.- .-. ... - ..- ...- .-- -..- "
    "-.-- --.. ----- .---- ..--- ...-- ....- ..... "
    "-.... --... ---.. ----.".split(),
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
))


def detect_carriers(iq, rate):
    if len(iq) < 2048:
        return []

    f, _, z = stft(
        iq, fs=rate,
        nperseg=2048,
        noverlap=1536,
        return_onesided=False
    )

    f = np.fft.fftshift(f)
    power = np.abs(np.fft.fftshift(z, axes=0)) ** 2

    spectrum = np.percentile(power, 95, axis=1)
    background = median_filter(spectrum, size=51)

    contrast = 10 * np.log10(
        (spectrum + 1e-20) / (background + 1e-20)
    )

    peaks, _ = find_peaks(
        contrast, height=8, distance=8
    )

    peaks = sorted(
        (
            p for p in peaks
            if abs(f[p]) <= min(3000, rate * 0.4)
        ),
        key=lambda p: contrast[p],
        reverse=True
    )

    return [
        (float(f[p]), float(contrast[p]))
        for p in peaks[:3]
    ]


def envelope_noise(envelope):
    noise = np.percentile(envelope, 30)
    if noise <= 0:
        noise = max(np.max(envelope) * 0.001, 1e-20)
    return noise


def decode_envelope(envelope, rate, threshold, *, noise=None):
    if noise is None:
        noise = envelope_noise(envelope)
    active = envelope > noise * threshold

    edges = np.flatnonzero(
        np.diff(np.r_[False, active, False])
    )

    pulses = [
        (a / rate, b / rate)
        for a, b in edges.reshape(-1, 2)
        if b - a >= rate * 0.025
    ]

    if len(pulses) < 12:
        return None

    durations = np.array([
        b - a for a, b in pulses
    ])

    dots = np.arange(0.025, 0.241, 0.001)
    ratios = durations[:, None] / dots

    errors = np.minimum(
        abs(ratios - 1),
        abs(ratios - 3)
    )

    scores = np.mean(errors < 0.35, axis=0)

    best = int(np.argmax(scores))
    dot = float(dots[best])
    timing = float(scores[best])

    if timing < 0.75:
        return None

    groups = []
    current = ""

    for i, (a, b) in enumerate(pulses):
        if i:
            gap = a - pulses[i - 1][1]

            if gap >= 2 * dot:
                if current:
                    groups.append(current)

                current = ""

                if gap >= 5 * dot:
                    groups.append("/")

        ratio = (b - a) / dot

        if 0.65 <= ratio <= 1.35:
            current += "."
        elif 2.65 <= ratio <= 3.35:
            current += "-"
        else:
            current += "?"

    if current:
        groups.append(current)

    text = "".join(
        " " if g == "/" else MORSE.get(g, "?")
        for g in groups
    )

    chars = text.replace(" ", "")
    validity = sum(
        c != "?" for c in chars
    ) / max(len(chars), 1)

    return {
        "text": text,
        "morse": " ".join(groups),
        "timing": timing,
        "validity": validity,
        "score": timing * validity,
        "wpm": 1.2 / dot,
        "start_seconds": pulses[0][0],
        "end_seconds": pulses[-1][1],
    }


def recover_static(iq, rate):
    iq = np.asarray(iq, dtype=np.complex64)

    if (
        iq.ndim != 1
        or rate < 4000
        or len(iq) < rate * 2
        or not np.isfinite(iq).all()
    ):
        return None

    carriers = detect_carriers(iq, rate)

    if not carriers:
        return None

    seconds = np.arange(len(iq)) / rate
    results = []

    for carrier, contrast in carriers:
        for correction in (-10, 0, 10):
            offset = carrier + correction

            tuned = iq * np.exp(
                -2j * np.pi * offset * seconds
            )

            for bandwidth in (50, 70, 100, 150):
                filtered = sosfiltfilt(
                    butter(
                        4, bandwidth / 2,
                        fs=rate, output="sos"
                    ),
                    tuned
                )

                power = np.abs(filtered) ** 2

                for smoothing in (20, 40, 60):
                    envelope = uniform_filter1d(
                        power,
                        max(1, int(rate * smoothing / 1000))
                    )

                    noise = envelope_noise(envelope)
                    for threshold in (2, 3, 4, 5):
                        result = decode_envelope(envelope, rate, threshold, noise=noise)

                        if result is None:
                            continue

                        result.update({
                            "carrier_offset_hz": offset,
                            "carrier_contrast_db": contrast,
                            "bandwidth_hz": bandwidth,
                            "smoothing_ms": smoothing,
                            "threshold": threshold,
                        })

                        results.append(result)

    if not results:
        return None

    results.sort(
        key=lambda r: r["score"],
        reverse=True
    )

    best = results[0]
    votes = Counter()
    evidence = {}

    for candidate in results[1:30]:
        match = SequenceMatcher(
            None,
            best["text"],
            candidate["text"],
            autojunk=False
        ).find_longest_match()

        fragment = best["text"][
            match.a:match.a + match.size
        ].strip()

        if (
            len(fragment) < 5
            or "?" in fragment
            or len(set(fragment.replace(" ", ""))) < 3
        ):
            continue

        votes[fragment] += 1

        evidence.setdefault(fragment, set()).add((
            candidate["bandwidth_hz"],
            candidate["smoothing_ms"],
            candidate["threshold"]
        ))

    supported = [
        text for text in votes
        if votes[text] >= 3
        and len(evidence[text]) >= 3
    ]

    if not supported:
        return None

    text = max(
        supported,
        key=lambda value: (
            len(value), votes[value]
        )
    )

    reverse = {
        value: key for key, value in MORSE.items()
    }

    return {
        **best,
        "text": text,
        "morse": " ".join(
            "/" if c == " " else reverse[c]
            for c in text
        ),
        "full_candidate": best["text"],
        "full_candidate_morse": best["morse"],
        "support_count": votes[text] + 1,
        "parameter_variants": len(evidence[text]),
        "verified": False,
        "partial": True,
        "decoder_version": VERSION,
    }


def trim_morse_audio(audio, rate, result, origin_seconds=0.0):
    """Preserve received Morse with two seconds of context."""
    import math

    try:
        start = float(result["start_seconds"]) - origin_seconds
        end = float(result["end_seconds"]) - origin_seconds
    except (KeyError, TypeError, ValueError):
        return audio

    duration = len(audio) / rate

    if not (
        math.isfinite(start)
        and math.isfinite(end)
        and 0 <= start < end <= duration + 1 / rate
    ):
        return audio

    first = max(0, math.floor((start - 2.0) * rate))
    last = min(len(audio), math.ceil((end + 2.0) * rate))

    if last - first < rate * 2:
        return audio

    return audio[first:last]


def recovered_audio(iq, rate, result):
    """Demodulate actual received IQ, not synthesized Morse."""

    origin_seconds = 0.0
    if result.get("recovery_method") == "adaptive_carrier":
        from app.cw_adaptive import apply_track

        a = result["burst_start_sample"]
        b = result["burst_end_sample"]
        original_a = a
        a = max(0, a - int(2 * rate))
        b = min(len(iq), b + int(2 * rate))
        origin_seconds = a / rate

        iq = apply_track(
            iq[a:b],
            rate,
            np.asarray(result["tracking_times"]) + (original_a - a) / rate,
            result["tracking_frequencies"],
        )

        iq = sosfiltfilt(
            butter(
                4,
                result["tracking_bandwidth_hz"] / 2,
                fs=rate,
                output="sos",
            ),
            iq,
        )

        iq *= np.exp(
            2j * np.pi * 700 * np.arange(len(iq)) / rate
        )

    seconds = np.arange(len(iq)) / rate

    tuned = iq * np.exp(
        -2j * np.pi
        * result["carrier_offset_hz"]
        * seconds
    )

    filtered = sosfiltfilt(
        butter(
            4, result["bandwidth_hz"] / 2,
            fs=rate, output="sos"
        ),
        tuned
    )

    audio = np.real(
        filtered * np.exp(
            2j * np.pi * 700 * seconds
        )
    )

    audio = trim_morse_audio(
        audio, rate, result, origin_seconds
    )

    scale = max(
        np.percentile(np.abs(audio), 99.9),
        1e-20
    )

    return np.clip(
        audio / scale * 28000,
        -32767, 32767
    ).astype("<i2")






def recover(iq, rate):
    iq = np.asarray(iq, dtype=np.complex64)

    if (
        iq.ndim != 1
        or not 4000 <= rate <= 48000
        or not rate * 2 <= len(iq) <= rate * 120
        or not np.isfinite(iq).all()
    ):
        return None

    result = recover_static(iq, rate)

    if result is not None:
        result["recovery_method"] = "static_carrier"
        return result

    from app.cw_adaptive import recover_adaptive

    return recover_adaptive(iq, rate)


def recover_all(iq, rate):
    """Recover independent Morse bursts without merging carriers."""
    from app.cw_bursts import detect_audio_bursts

    iq = np.asarray(iq, dtype=np.complex64)

    if (
        iq.ndim != 1
        or not 4000 <= rate <= 48000
        or not rate * 2 <= len(iq) <= rate * 120
        or not np.isfinite(iq).all()
    ):
        return []

    seconds = np.arange(len(iq)) / rate
    results = []
    scanned_windows = {}

    for carrier, contrast in detect_carriers(iq, rate):
        tuned = iq * np.exp(
            -2j * np.pi * carrier * seconds
        )

        filtered = sosfiltfilt(
            butter(
                4, 35,
                fs=rate,
                output="sos",
            ),
            tuned,
        )

        audio = np.real(
            filtered * np.exp(
                2j * np.pi * 700 * seconds
            )
        )

        windows = detect_audio_bursts(audio, rate)

        for start, end in windows:
            a = max(0, int((start - 0.5) * rate))
            b = min(len(iq), int((end + 0.5) * rate))

            if b - a < rate * 2:
                continue

            candidates = []

            for index, padding in enumerate(
                (0.5, 0.0, 0.25, 0.75, 1.0, 0.1, 0.4)
            ):
                a = max(0, int((start - padding) * rate))
                b = min(len(iq), int((end + padding) * rate))

                if b - a < rate * 2:
                    continue

                key = (a, b)

                if key not in scanned_windows:
                    scanned_windows[key] = recover_static(
                        iq[a:b], rate
                    )

                candidate = scanned_windows[key]

                if (
                    candidate is None
                    or abs(
                        candidate["carrier_offset_hz"] - carrier
                    ) > 75
                ):
                    isolated_key = (a, b, float(carrier))

                    if isolated_key not in scanned_windows:
                        isolated = sosfiltfilt(
                            butter(
                                4, 75,
                                fs=rate,
                                output="sos",
                            ),
                            tuned[a:b],
                        )

                        restored = (
                            isolated * np.exp(
                                2j * np.pi * carrier * seconds[a:b]
                            )
                        ).astype(np.complex64)

                        scanned_windows[isolated_key] = recover_static(
                            restored, rate
                        )

                    candidate = scanned_windows[isolated_key]

                if (
                    candidate is None
                    or abs(
                        candidate["carrier_offset_hz"] - carrier
                    ) > 75
                ):
                    continue

                candidates.append((candidate, a, b))

                if index == 0:
                    break

            if not candidates:
                continue

            result, a, b = max(
                candidates,
                key=lambda item: (
                    len(item[0]["text"].replace(" ", "")),
                    item[0].get("timing", 0),
                    item[0].get("support_count", 0),
                    item[0].get("parameter_variants", 0),
                ),
            )

            result = dict(result)
            result["recovery_method"] = "static_carrier"

            result["start_seconds"] += a / rate
            result["end_seconds"] += a / rate

            if result.get("recovery_method") == "adaptive_carrier":
                result["burst_start_sample"] += a
                result["burst_end_sample"] += a

            result["detection_carrier_hz"] = float(carrier)
            result["detection_contrast_db"] = float(contrast)

            results.append(result)

    if not results:
        original = recover(iq, rate)
        return [original] if original is not None else []

    # Search uncovered time intervals for drifting carriers.
    from app.cw_adaptive import burst_candidates, recover_adaptive

    adaptive_windows = set()
    static_results = tuple(results)

    for burst in burst_candidates(iq, rate):
        if burst["strength"] < 25:
            continue

        start = burst["start"]
        end = burst["end"]

        covered = any(
            min(end, result["end_seconds"])
            > max(start, result["start_seconds"])
            and abs(
                burst["carrier"] - result["carrier_offset_hz"]
            ) <= 300
            for result in results
        )

        if covered:
            continue

        a = max(0, int((start - 1.0) * rate))
        b = min(len(iq), int((end + 1.0) * rate))

        if b - a < rate * 2:
            continue

        key = (a, b)

        if key in adaptive_windows:
            continue

        adaptive_windows.add(key)

        result = recover_adaptive(iq[a:b], rate)

        if result is None:
            continue

        result = dict(result)

        result["start_seconds"] += a / rate
        result["end_seconds"] += a / rate
        result["burst_start_sample"] += a
        result["burst_end_sample"] += a

        result["detection_carrier_hz"] = float(
            burst["carrier"]
        )
        result["detection_contrast_db"] = float(
            burst["strength"]
        )

        tracking_center = result.get(
            "tracking_center_hz",
            result["carrier_offset_hz"],
        )

        if abs(tracking_center - burst["carrier"]) > 300:
            continue

        duplicate_static = any(
            min(
                result["end_seconds"],
                previous["end_seconds"],
            ) > max(
                result["start_seconds"],
                previous["start_seconds"],
            )
            and abs(
                tracking_center
                - previous["carrier_offset_hz"]
            ) <= 300
            for previous in static_results
        )

        if duplicate_static:
            continue

        results.append(result)

    # Prefer independently recovered shorter messages over
    # candidates spanning multiple separate transmissions.
    def quality(result):
        return (
            result.get("timing", 0),
            result.get("support_count", 0),
            result.get("detection_contrast_db", 0),
            len(result["text"]),
        )

    accepted = []

    for result in sorted(
        results,
        key=lambda r: (
            r["end_seconds"] - r["start_seconds"],
            tuple(-v for v in quality(r)),
        ),
    ):
        start = result["start_seconds"]
        end = result["end_seconds"]

        overlaps = [
            other for other in accepted
            if min(end, other["end_seconds"])
            > max(start, other["start_seconds"])
            and abs(
                result.get(
                    "tracking_center_hz",
                    result["carrier_offset_hz"],
                )
                - other.get(
                    "tracking_center_hz",
                    other["carrier_offset_hz"],
                )
            ) <= 100
        ]

        if len(overlaps) >= 2:
            continue

        if overlaps:
            other = overlaps[0]

            if quality(result) > quality(other):
                accepted.remove(other)
                accepted.append(result)

            continue

        accepted.append(result)

    return sorted(
        accepted,
        key=lambda result: result["start_seconds"],
    )
