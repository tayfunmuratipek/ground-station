"""Bounded secondary LoRa packet recovery."""

import json
import logging
import os
import subprocess
import tempfile
import time
from pathlib import Path

import numpy as np
from scipy.signal import resample_poly

from app.lora_scan import candidates

log = logging.getLogger(__name__)

VERSION = "0.1.0"
SAMPLE_RATE = 250000
BANDWIDTH = 125000

PROFILES = {
    (57794, 400265000): {
        "sf": (10,),
        "ldro": (1, 0, 2),
        "sync": (0x12,),
    },
}

DEFAULT_PROFILE = {
    "sf": (7, 8, 9, 10, 11, 12),
    "ldro": (1, 0, 2),
    "sync": (0x12,),
}


def find_bursts(raw, rate, spreading_factors, deadline):
    from app.radio_modes import complex_iq

    hits = {}

    for pos in range(0, len(raw), 4 * rate):
        if time.monotonic() >= deadline:
            break

        samples = complex_iq(
            raw[pos:pos + 6 * rate]
        )

        if len(samples) < rate // 10:
            continue

        signal = resample_poly(
            samples, SAMPLE_RATE, rate
        )

        for sf in spreading_factors:
            for offset, strength in candidates(signal, sf):
                absolute = pos / rate + offset

                key = (sf, int(absolute))

                if strength > hits.get(key, (0, 0))[1]:
                    hits[key] = (absolute, strength)

    ranked = sorted(
        [
            (sf, offset, strength)
            for (sf, _), (offset, strength) in hits.items()
        ],
        key=lambda item: item[2],
        reverse=True,
    )

    selected = []

    for sf, offset, strength in ranked:
        if any(
            old_sf == sf and abs(old_offset - offset) < 2
            for old_sf, old_offset, _ in selected
        ):
            continue

        selected.append((sf, offset, strength))

        if len(selected) >= 24:
            break

    return selected


def recover(
    iq,
    rate,
    frequency,
    norad_id=None,
    budget_seconds=90,
):
    from app.radio_modes import complex_iq

    deadline = time.monotonic() + budget_seconds

    raw = np.memmap(
        iq, dtype=np.int8, mode="r"
    ).reshape(-1, 2)

    profile = PROFILES.get(
        (norad_id, round(frequency)),
        DEFAULT_PROFILE,
    )

    bursts = find_bursts(
        raw, rate, profile["sf"], deadline
    )

    log.info("LoRa recovery: %s candidates", len(bursts))

    worker = Path(__file__).with_name(
        "gr_lora_recovery_worker.py"
    )

    python = os.environ.get(
        "GS_LORA_RECOVERY_PYTHON",
        "/usr/bin/python3",
    )

    seen = set()
    results = []

    offsets = (
        0, -2500, 2500,
        -5000, 5000,
        -7500, 7500,
        -10000, 10000,
        -9500, 9500,
        -10500, 10500,
    )

    with tempfile.TemporaryDirectory(
        prefix="lora-recovery-"
    ) as tmp:

        source = Path(tmp) / "candidate.cf32"
        output = Path(tmp) / "frames.json"

        for sf, position, strength in bursts:

            if time.monotonic() >= deadline:
                break

            start = max(0, position - 1.5)
            duration = 3 + (1 << sf) * 400 / BANDWIDTH

            samples = complex_iq(
                raw[
                    int(start * rate):
                    int((start + duration) * rate)
                ]
            )

            if not len(samples):
                continue

            samples -= samples.mean()

            signal = resample_poly(
                samples, SAMPLE_RATE, rate
            )

            t = np.arange(
                len(signal), dtype=np.float64
            ) / SAMPLE_RATE

            found = False

            for ldro in profile["ldro"]:
                if found:
                    break

                for offset in offsets:
                    if found:
                        break

                    shifted = signal * np.exp(
                        -2j * np.pi * offset * t
                    )

                    (shifted / 128).astype("<c8").tofile(
                        source
                    )

                    for sync in profile["sync"]:
                        if found:
                            break

                        for soft in (True, False):

                            remaining = deadline - time.monotonic()

                            if remaining <= 0:
                                return results

                            output.unlink(missing_ok=True)

                            try:
                                subprocess.run(
                                    [
                                        python, "-I", str(worker),
                                        str(source), str(output),
                                        str(frequency + offset),
                                        str(sf), str(ldro),
                                        hex(sync), str(int(soft)),
                                    ],
                                    timeout=min(6, remaining),
                                    check=True,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE,
                                )

                                packets = json.loads(
                                    output.read_text()
                                )

                            except (
                                OSError, ValueError,
                                subprocess.SubprocessError,
                            ) as error:
                                log.warning(
                                    "LoRa recovery worker: %s",
                                    error,
                                )
                                continue

                            for value in packets:
                                payload = bytes.fromhex(value)

                                if payload in seen:
                                    continue

                                seen.add(payload)

                                results.append({
                                    "payload_hex": payload.hex(),
                                    "sf": sf,
                                    "bandwidth_hz": BANDWIDTH,
                                    "ldro_mode": ldro,
                                    "sync_word": sync,
                                    "offset_hz": offset,
                                    "soft_decoding": soft,
                                    "burst_seconds": position,
                                    "crc_valid": True,
                                })

                                found = True

                            if found:
                                break

    return results
