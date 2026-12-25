"""Residual CW carrier estimation after orbital Doppler correction."""

import numpy as np
from scipy.ndimage import gaussian_filter1d

VERSION = "0.2.0"


def estimate_residual_track(times, offsets, duration):
    times = np.asarray(times, dtype=np.float64)
    offsets = np.asarray(offsets, dtype=np.float64)

    if (
        times.ndim != 1
        or times.shape != offsets.shape
        or not np.isfinite(duration)
        or duration <= 0
    ):
        return None

    valid = (
        np.isfinite(times)
        & np.isfinite(offsets)
        & (times >= 0)
        & (times <= duration)
        & (np.abs(offsets) <= 2500)
    )

    times = times[valid]
    offsets = offsets[valid]

    if len(times) < 40:
        return None

    order = np.argsort(times)
    times = times[order]
    offsets = offsets[order]

    reference_time = float(np.median(times))
    relative_times = times - reference_time

    extent = 2500 + 30 * np.max(np.abs(relative_times))
    edges = np.arange(
        -extent - 25,
        extent + 50,
        25.0,
    )

    centers = (edges[:-1] + edges[1:]) / 2

    candidates = []

    for slope in np.arange(-30.0, 30.01, 0.5):
        intercepts = offsets - slope * relative_times

        histogram, _ = np.histogram(
            intercepts,
            bins=edges,
        )

        density = gaussian_filter1d(
            histogram.astype(float),
            sigma=1.0,
        )

        peak = int(np.argmax(density))
        intercept = centers[peak]

        errors = offsets - (
            intercept + slope * relative_times
        )

        selected = np.abs(errors) <= 35

        count = int(selected.sum())

        if count < max(40, len(times) * 0.20):
            continue

        t = times[selected]

        if np.ptp(t) < 2:
            continue

        coverage = float(np.ptp(t) / duration)

        if coverage < 0.20:
            continue

        occupied = len(
            np.unique(np.floor(t / 2))
        )

        rms = float(
            np.sqrt(np.mean(errors[selected] ** 2))
        )

        candidates.append((
            count,
            occupied,
            coverage,
            -rms,
            selected,
        ))

    if not candidates:
        return None

    candidates.sort(
        key=lambda item: item[:4],
        reverse=True,
    )

    best = None
    best_rank = None

    for candidate in candidates[:12]:
        selected = candidate[4]

        for _ in range(6):
            t = times[selected]
            f = offsets[selected]

            if len(t) < 40 or np.ptp(t) < 2:
                break

            slope, intercept = np.polyfit(t, f, 1)

            errors = offsets - (
                intercept + slope * times
            )

            updated = np.abs(errors) <= 35

            if np.array_equal(updated, selected):
                break

            selected = updated

        t = times[selected]
        f = offsets[selected]

        if len(t) < 40 or np.ptp(t) < 2:
            continue

        slope, intercept = np.polyfit(t, f, 1)

        errors = f - (intercept + slope * t)

        rms = float(np.sqrt(np.mean(errors ** 2)))
        support = len(t) / len(times)
        coverage = float(np.ptp(t) / duration)

        if (
            rms > 35
            or support < 0.20
            or coverage < 0.20
            or abs(slope) > 30
        ):
            continue

        occupied = len(
            np.unique(np.floor(t / 2))
        )

        rank = (
            len(t),
            occupied,
            coverage,
            -rms,
        )

        if best_rank is not None and rank <= best_rank:
            continue

        best_rank = rank

        best = {
            "version": VERSION,
            "offset_hz": float(intercept),
            "drift_hz_s": float(slope),
            "residual_rms_hz": rms,
            "observations": int(len(t)),
            "support": float(support),
            "coverage": coverage,
            "occupied_time_bins": int(occupied),
            "observed_start_seconds": float(t.min()),
            "observed_end_seconds": float(t.max()),
            "verified": False,
        }

    return best


def refine_residual_track(times, offsets, duration, track):
    """Refine a linear carrier model using supported local observations."""

    times = np.asarray(times, dtype=np.float64)
    offsets = np.asarray(offsets, dtype=np.float64)

    if (
        times.ndim != 1
        or times.shape != offsets.shape
        or not np.isfinite(duration)
        or not 0 < duration <= 1200
    ):
        raise ValueError("Invalid carrier observations")

    intercept = float(track["offset_hz"])
    slope = float(track["drift_hz_s"])

    if not np.isfinite([intercept, slope]).all():
        raise ValueError("Invalid linear carrier model")

    valid = (
        np.isfinite(times)
        & np.isfinite(offsets)
        & (times >= 0)
        & (times <= duration)
    )

    times = times[valid]
    offsets = offsets[valid]

    residual = offsets - (
        intercept + slope * times
    )

    knots = []
    corrections = []

    for start in np.arange(0, duration, 1.0):
        selected = (
            (times >= start)
            & (times < start + 1.0)
            & (np.abs(residual) <= 75)
        )

        if selected.sum() < 5:
            continue

        values = residual[selected]
        median = np.median(values)
        mad = np.median(np.abs(values - median))

        if mad > 15:
            continue

        knots.append(float(np.median(times[selected])))
        corrections.append(float(median))

    grid = np.arange(0, duration + 0.1, 0.1)
    local = np.zeros_like(grid)

    if len(knots) >= 2:
        weights = np.zeros_like(grid)
        weighted = np.zeros_like(grid)

        for knot, correction in zip(knots, corrections):
            first = np.searchsorted(grid, knot - 2.0)
            last = np.searchsorted(
                grid, knot + 2.0, side="right"
            )

            distance = np.abs(grid[first:last] - knot)

            weight = np.exp(
                -0.5 * (distance / 0.75) ** 2
            )

            weights[first:last] += weight
            weighted[first:last] += weight * correction

        local = weighted / np.maximum(weights, 0.5)

        local = gaussian_filter1d(
            local,
            sigma=3,
        )

        local = np.clip(local, -75, 75)

    frequencies = intercept + slope * grid + local

    return {
        "times": grid,
        "frequencies": frequencies,
        "corrections": local,
        "local_observations": len(knots),
        "verified": False,
    }


def observe_residual_carrier(iq, rate):
    """Extract residual carrier observations from Doppler-corrected IQ.

    Process bounded STFT blocks while preserving recording-wide timestamps.
    Frequencies are relative to the already corrected channel center.
    """

    from scipy.signal import stft

    iq = np.asarray(iq)

    if (
        iq.ndim != 1
        or not 4000 <= rate <= 48000
        or not rate * 2 <= len(iq) <= rate * 1200
        or not np.isfinite(iq).all()
    ):
        return np.empty(0), np.empty(0)

    window = max(256, round(rate * 0.08192))
    hop = max(1, round(rate * 0.02048))
    nfft = 2 ** int(np.ceil(np.log2(window * 4)))

    block_size = hop * max(1, int(10 * rate / hop))

    times = []
    offsets = []

    for start in range(0, len(iq), block_size):
        stop = min(
            len(iq),
            start + block_size + window,
        )

        block = iq[start:stop]

        if len(block) < window:
            continue

        f, t, z = stft(
            block,
            fs=rate,
            nperseg=window,
            noverlap=window - hop,
            nfft=nfft,
            return_onesided=False,
            boundary=None,
            padded=False,
        )

        band = np.abs(f) <= min(2500, rate * 0.4)

        frequencies = f[band]
        power = np.abs(z[band]) ** 2

        if not len(frequencies):
            continue

        # Estimate the local spectral noise floor.
        noise = np.maximum(
            np.median(power, axis=0),
            1e-20,
        )

        contrast = 10 * np.log10(
            np.maximum(power, 1e-20) / noise
        )

        peaks = np.argmax(contrast, axis=0)
        columns = np.arange(len(t))

        reliable = (
            (contrast[peaks, columns] >= 13)
            & (t < block_size / rate)
        )

        times.extend(
            (t[reliable] + start / rate).tolist()
        )

        offsets.extend(
            frequencies[peaks[reliable]].tolist()
        )

    return (
        np.asarray(times, dtype=np.float64),
        np.asarray(offsets, dtype=np.float64),
    )
