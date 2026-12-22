"""Scientific continuous-wave RF beacon observations."""

from datetime import datetime, timedelta, timezone

import numpy as np
from scipy.fft import fft, fftshift

from app.decoder_registry import DecoderDefinition

VERSION = "0.1.0"
SUPPORTED_CARRIERS = {44349: (400900000,)}


def analyze_beacon(chunks, rate, center, target, doppler_track):
    rate = int(rate)
    track = np.asarray(doppler_track, dtype=float)

    if rate < 16000:
        raise ValueError("Insufficient sample rate")

    if (
        track.ndim != 2
        or track.shape[1] != 2
        or len(track) < 2
        or not np.isfinite(track).all()
        or np.any(np.diff(track[:, 0]) <= 0)
    ):
        raise ValueError("Invalid Doppler track")

    n = 2 ** int(np.floor(np.log2(rate / 8)))
    resolution = rate / n
    window = np.hanning(n).astype(np.float32)
    frequencies = fftshift(np.fft.fftfreq(n, 1 / rate))
    normalization = float(window.sum()) ** 2

    pending = bytearray()
    groups = []
    position = 0

    for chunk in chunks:
        pending.extend(chunk)

        while len(pending) >= 2 * n:
            block = bytes(pending[:2 * n])
            del pending[:2 * n]

            seconds = (position + n / 2) / rate
            position += n

            candidates = []
            groups.append(candidates)

            if not track[0, 0] <= seconds <= track[-1, 0]:
                continue

            predicted = float(np.interp(
                seconds, track[:, 0], track[:, 1]
            ))

            expected = target - center + predicted

            if abs(expected) + 6000 >= rate / 2:
                continue

            raw = np.frombuffer(
                block, dtype=np.int8
            ).reshape(-1, 2)

            z = (
                raw[:, 0].astype(np.float32)
                + 1j * raw[:, 1].astype(np.float32)
            )

            power = np.abs(fftshift(fft(z * window))) ** 2
            distance = np.abs(frequencies - expected)

            search = np.flatnonzero(
                (distance <= 4000)
                & (np.abs(frequencies) >= 50)
            )

            noise = (
                (distance >= 4500)
                & (distance <= 6000)
            )

            if len(search) < 3 or not noise.any():
                continue

            floor = max(float(np.median(power[noise])), 1e-12)

            local = search[
                (search > 3) & (search < n - 4)
            ]

            peaks = local[
                (power[local] >= power[local - 1])
                & (power[local] >= power[local + 1])
            ]

            peaks = sorted(
                peaks, key=lambda k: power[k], reverse=True
            )[:8]

            for k in peaks:
                contrast = 10 * np.log10(
                    max(float(power[k]), 1e-12) / floor
                )

                if contrast < 15:
                    continue

                a, b, c = np.log(
                    np.maximum(power[k-1:k+2], 1e-12)
                )

                denominator = a - 2*b + c

                correction = (
                    float(np.clip(
                        0.5 * (a-c) / denominator,
                        -0.5, 0.5
                    ))
                    if denominator != 0 else 0.0
                )

                measured = (
                    center + frequencies[k]
                    + correction * resolution
                )

                doppler = measured - target

                intensity = max(
                    float(power[k-3:k+4].sum()) - 7*floor,
                    0.0
                ) / normalization

                candidates.append((
                    seconds, measured, doppler,
                    predicted, doppler-predicted,
                    contrast, intensity
                ))

    total = len(groups)

    if total < 20:
        return None

    residuals = [
        row[4] for group in groups for row in group
    ]

    if not residuals:
        return None

    counts, edges = np.histogram(
        residuals, bins=np.arange(-4050, 4100, 50)
    )

    best = None

    for index in np.argsort(counts)[-8:]:
        if not counts[index]:
            continue

        bias = (edges[index] + edges[index+1]) / 2
        selected = []

        for group in groups:
            matches = [
                row for row in group
                if abs(row[4]-bias) <= 75
            ]

            if matches:
                selected.append(min(
                    matches, key=lambda row: abs(row[4]-bias)
                ))

        if len(selected) < 20:
            continue

        data = np.asarray(selected)
        bias = float(np.median(data[:, 4]))

        rms = float(np.sqrt(np.mean(
            (data[:, 4]-bias)**2
        )))

        observed = float(np.polyfit(
            data[:, 0], data[:, 2], 1
        )[0])

        predicted = float(np.polyfit(
            data[:, 0], data[:, 3], 1
        )[0])

        if len(data)/total < 0.60:
            continue

        if np.ptp(data[:, 3]) < 200:
            continue

        if rms > 25:
            continue

        if abs(observed-predicted) > max(
            1.0, abs(predicted)*0.10
        ):
            continue

        score = (len(data), -rms)

        if best is None or score > best[0]:
            best = (
                score, data, bias, rms,
                observed, predicted
            )

    if best is None:
        return None

    _, data, bias, rms, observed, predicted = best

    relative = 10*np.log10(
        np.maximum(data[:, 6], 1e-12)
        / max(float(np.median(data[:, 6])), 1e-12)
    )

    return {
        "version": VERSION,
        "measurement_source": "ground_station_rf",
        "identity_evidence": "orbital_doppler_match",
        "nominal_frequency_hz": float(target),
        "duration_seconds": (position + len(pending)//2)/rate,
        "valid_observations": len(data),
        "total_windows": total,
        "coverage_percent": 100*len(data)/total,
        "fft_resolution_hz": resolution,
        "frequency_min_hz": float(data[:, 1].min()),
        "frequency_max_hz": float(data[:, 1].max()),
        "frequency_bias_hz": bias,
        "doppler_residual_rms_hz": rms,
        "observed_slope_hz_s": observed,
        "predicted_slope_hz_s": predicted,
        "median_spectral_contrast_db": float(
            np.median(data[:, 5])
        ),
        "relative_power_p05_db": float(
            np.percentile(relative, 5)
        ),
        "relative_power_p95_db": float(
            np.percentile(relative, 95)
        ),
        "calibrated_power": False,
        "ionospheric_scintillation_verified": False,
        "time_series": [
            {
                "seconds": round(float(row[0]), 4),
                "frequency_hz": round(float(row[1]), 3),
                "doppler_hz": round(float(row[2]), 3),
                "predicted_doppler_hz": round(float(row[3]), 3),
                "residual_hz": round(float(row[4]-bias), 3),
                "spectral_contrast_db": round(float(row[5]), 2),
                "relative_power_db": round(float(relative[i]), 2),
            }
            for i, row in enumerate(data)
        ],
    }


class ScienceBeacon:

    def __init__(self, doppler_at):
        self.doppler_at = doppler_at

    def __call__(self, chunks, context):
        norad = int(context["norad_id"])
        target = float(context["frequency_hz"])

        if target not in SUPPORTED_CARRIERS.get(norad, ()):
            raise ValueError("Unsupported scientific beacon")

        recording = context["iq_recording"]
        meta = recording["metadata"]

        if meta["sample_format"] != "ci8_interleaved":
            raise ValueError("Unsupported IQ format")

        rate = int(meta["sample_rate_hz"])
        center = float(meta["center_frequency_hz"])

        start = meta["started_at"]

        if isinstance(start, str):
            start = datetime.fromisoformat(
                start.replace("Z", "+00:00")
            )

        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)

        duration = recording["file_size_bytes"] / (2*rate)

        offsets = list(np.arange(0, duration, 1.0))
        offsets.append(duration)

        track = []

        for offset in offsets:
            result = self.doppler_at(
                norad,
                target,
                start + timedelta(seconds=float(offset))
            )

            track.append([
                float(offset),
                float(result["doppler_shift_hz"])
            ])

        observation = analyze_beacon(
            chunks, rate, center, target, track
        )

        if observation is None:
            context["_no_output"] = "No reliable beacon detected"
            return []

        content = (
            "Ground station RF beacon observation: "
            f"{observation['valid_observations']} measurements; "
            f"Doppler residual RMS "
            f"{observation['doppler_residual_rms_hz']:.2f} Hz; "
            f"median spectral contrast "
            f"{observation['median_spectral_contrast_db']:.2f} dB."
        )

        return [{
            "message_type": "rf_beacon_observation",
            "decode_status": "decoded",
            "captured_at": start,
            "message_content": content,
            "metadata": {
                "verified": False,
                "rf_beacon_observation": observation,
                "measurement_source": "ground_station_rf",
            }
        }]


def register_science_beacon(registry, doppler_at):
    registry.register(DecoderDefinition(
        name="science_beacon",
        protocols={"CW"},
        modulations={"CW"},
        data_formats={"CW"},
        supported_norad_ids=set(SUPPORTED_CARRIERS),
        carriers=SUPPORTED_CARRIERS,
        description="Scientific continuous RF beacon analyzer",
        available=callable(doppler_at),
        decoder=(
            ScienceBeacon(doppler_at)
            if callable(doppler_at) else None
        ),
        metadata={"version": VERSION},
    ))
