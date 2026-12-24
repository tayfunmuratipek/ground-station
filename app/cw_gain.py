"""Preserve weak CW signals using one gain per recording."""

import numpy as np


def quantize_cw(data, maximum_gain=16.0):
    samples = np.frombuffer(data, dtype="<f4")

    if len(samples) % 2:
        raise ValueError("Incomplete interleaved IQ sample")

    if not np.isfinite(samples).all():
        raise ValueError("Non-finite IQ samples")

    if not len(samples):
        return b"", 1.0

    peak = float(np.max(np.abs(samples)))

    gain = min(
        float(maximum_gain),
        120.0 / max(peak, 1e-20),
    )

    output = np.clip(
        np.rint(samples * gain),
        -128, 127,
    ).astype(np.int8)

    return output.tobytes(), gain
