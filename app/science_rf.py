"""Small, read-only spot checks. Channel contrast is not a calibrated SNR."""
import logging
from app.science_priority import load_catalog


def measure(recording, context):
    try:
        if str(context.get("norad_id")) not in load_catalog():
            return {}
        meta = recording["metadata"]
        if meta.get("sample_format") != "ci8_interleaved":
            return {}
        rate = int(meta["sample_rate_hz"])
        offset = float(context["frequency_hz"]) - float(meta["center_frequency_hz"])
        wide = context["protocol"] in ("LRPT", "LORA")
        return contrast(recording["iq_file_path"], rate, offset, wide)
    except Exception:
        logging.getLogger(__name__).warning("Science RF diagnostic unavailable", exc_info=True)
        return {}


def contrast(path, rate, offset, wide):
    import numpy as np
    half = 82000 if wide else 17000
    step = 185000 if wide else 46000
    if rate <= 0 or abs(offset) + step + half >= rate / 2:
        return {}
    size = 16384
    raw = np.memmap(path, dtype="i1", mode="r").reshape(-1, 2)
    if len(raw) < size:
        return {}
    freq = np.fft.fftfreq(size, 1 / rate) - offset
    bins = [abs(freq - delta) <= half for delta in (-step, 0, step)]
    taper = np.hanning(size)
    levels = []
    rails = 0
    # A 2 MS/s capture previously sampled just 98 ms of an entire pass.
    # Stagger successive checks to avoid locking to periodic beacons.
    count = min(128, max(12, int(2 * len(raw) / rate)), len(raw) // size)
    positions = np.linspace(0, len(raw) - size, count, dtype=int)
    if count > 12:
        jitter = (len(raw) // count - size) // 2
        if jitter:
            positions[1:-1] += np.random.default_rng(42).integers(-jitter, jitter+1, count-2)
    for i in positions:
        chunk = raw[i:i+size]
        rails += int(np.count_nonzero((chunk == -128) | (chunk == 127)))
        x = chunk[:, 0].astype(float) + 1j * chunk[:, 1]
        power = abs(np.fft.fft((x - x.mean()) * taper)) ** 2
        left, mid, right = [float(power[b].mean()) for b in bins]
        if min(mid, left, right) > 0:
            levels.append(10 * np.log10(2 * mid / (left + right)))
    result = dict(rf_windows=len(levels), rf_checked_ms=round(1000*size*len(levels)/rate), rf_rail_ppm=round(1e6*rails/(2*size*count)))
    if levels:
        result.update(rf_median_db10=round(float(np.median(levels))*10),
                      rf_peak_db10=round(float(max(levels))*10))
    return result
