"""Burst-local adaptive carrier tracking for CW recovery."""

import numpy as np

from scipy.signal import stft, butter, sosfiltfilt
from scipy.ndimage import (
    median_filter,
    gaussian_filter1d,
    binary_closing,
)


def burst_candidates(iq, rate):
    f, t, z = stft(
        iq,
        fs=rate,
        nperseg=1024,
        noverlap=896,
        nfft=4096,
        return_onesided=False,
    )

    power = np.abs(z) ** 2
    global_peak = np.percentile(power.max(axis=0), 90)

    candidates = []

    for center in range(-2500, 2501, 500):
        band = np.abs(f - center) <= 375

        frequencies = f[band]
        spectrum = power[band]

        if not len(frequencies):
            continue

        peak = np.argmax(spectrum, axis=0)

        contrast = 10 * np.log10(
            (spectrum.max(axis=0) + 1e-20)
            / (np.median(spectrum, axis=0) + 1e-20)
        )

        strong = contrast >= 13

        active = binary_closing(
            strong,
            structure=np.ones(
                max(1, int(0.65 * rate / 128)),
                dtype=bool,
            ),
        )

        edges = np.flatnonzero(
            np.diff(np.r_[False, active, False])
        )

        for a, b in edges.reshape(-1, 2):
            duration = (b - a) * 128 / rate

            if duration < 2:
                continue

            selected = strong[a:b]

            if selected.mean() < 0.20:
                continue

            # A stationary narrowband carrier has excellent spectral contrast
            # even when its amplitude never follows Morse keying. Reject it
            # before the much more expensive carrier/refinement search.
            peak_power = spectrum.max(axis=0)[a:b]
            if np.percentile(peak_power, 90) < global_peak * 0.01:
                continue
            modulation_db = 10 * np.log10(
                (np.percentile(peak_power, 90) + 1e-20)
                / (np.percentile(peak_power, 10) + 1e-20)
            )
            if modulation_db < 9:
                continue

            offsets = frequencies[peak[a:b]][selected]

            if np.percentile(offsets, 90) - np.percentile(offsets, 10) > 400:
                continue

            carrier = float(np.median(offsets))

            start = max(0, float(t[a]) - 1.0)
            end = min(len(iq) / rate, float(t[b - 1]) + 1.0)

            candidates.append({
                "start": start,
                "end": end,
                "carrier": carrier,
                "strength": float(np.median(contrast[a:b][selected])),
            })

    candidates.sort(
        key=lambda item: item["strength"],
        reverse=True,
    )

    selected = []

    for item in candidates:
        duplicate = any(
            abs(item["carrier"] - other["carrier"]) < 300
            and min(item["end"], other["end"])
                - max(item["start"], other["start"]) > 0
            for other in selected
        )

        if not duplicate:
            selected.append(item)

        if len(selected) >= 6:
            break

    return selected


def track_carrier(iq, rate, carrier):
    f, t, z = stft(
        iq,
        fs=rate,
        nperseg=1024,
        noverlap=896,
        nfft=4096,
        return_onesided=False,
    )

    band = np.abs(f - carrier) <= 375
    frequencies = f[band]
    power = np.abs(z[band]) ** 2

    if not len(frequencies):
        return None

    peak = np.argmax(power, axis=0)

    contrast = 10 * np.log10(
        (power.max(axis=0) + 1e-20)
        / (np.median(power, axis=0) + 1e-20)
    )

    reliable = contrast >= 10

    if reliable.sum() < 5:
        return None

    track = np.interp(
        t,
        t[reliable],
        frequencies[peak[reliable]],
    )

    track = median_filter(track, size=9)
    track = gaussian_filter1d(track, sigma=4)

    return t, track


def apply_track(iq, rate, times, frequencies):
    seconds = np.arange(len(iq)) / rate

    frequency = np.interp(
        seconds,
        times,
        frequencies,
    )

    phase = 2 * np.pi * np.cumsum(frequency) / rate

    return iq * np.exp(-1j * phase)


def recover_adaptive(iq, rate):
    from app.cw_recovery import recover_static

    results = []

    for burst in burst_candidates(iq, rate):
        burst_results = []

        for padding in (0.5, 1.0, 0.0):
            a = max(0, int((burst["start"] - padding) * rate))
            b = min(len(iq), int((burst["end"] + padding) * rate))

            segment = iq[a:b]
            seconds = np.arange(len(segment)) / rate
            rotor = np.exp(2j * np.pi * 700 * seconds)

            for correction in (0, -100, 100, -50, 50):
                tracking = track_carrier(
                    segment,
                    rate,
                    burst["carrier"] + correction,
                )

                if tracking is None:
                    continue

                times, frequencies = tracking

                corrected = apply_track(
                    segment, rate, times, frequencies
                )

                for bandwidth in (70, 150, 300):
                    filtered = sosfiltfilt(
                        butter(
                            4,
                            bandwidth / 2,
                            fs=rate,
                            output="sos",
                        ),
                        corrected,
                    )

                    candidate = (
                        filtered * rotor
                    ).astype(np.complex64)

                    result = recover_static(candidate, rate)

                    if result is None:
                        continue

                    result.update({
                        "recovery_method": "adaptive_carrier",
                        "burst_start_sample": a,
                        "burst_end_sample": b,
                        "tracking_times": times.tolist(),
                        "tracking_frequencies": frequencies.tolist(),
                        "tracking_bandwidth_hz": bandwidth,
                        "tracking_center_hz": burst["carrier"] + correction,
                        "tracking_padding_seconds": padding,
                        "start_seconds": float(result["start_seconds"]) + a / rate,
                        "end_seconds": float(result["end_seconds"]) + a / rate,
                        "verified": False,
                    })

                    burst_results.append(result)

                # Require agreement across distinct filter widths.
                for candidate in burst_results:
                    text = candidate["text"]

                    agreeing = [
                        other for other in burst_results
                        if text in other["text"]
                        or other["text"] in text
                    ]

                    widths = {
                        other["tracking_bandwidth_hz"]
                        for other in agreeing
                    }

                    if len(widths) >= 2:
                        candidate["adaptive_bandwidth_support"] = len(widths)
                        results.append(candidate)

                if results:
                    break

            if results:
                break

        if results:
            break

    if not results:
        return None

    return max(
        results,
        key=lambda result: (
            len(result["text"]),
            result["support_count"],
            result["score"],
        ),
    )
