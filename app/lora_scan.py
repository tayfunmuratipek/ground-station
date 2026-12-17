"""Look for repeated LoRa upchirps before attempting expensive packet recovery."""
import numpy as np


class ScanLimit(TimeoutError):
    retryable = False


def candidates(signal, sf):
    # At bandwidth rate a cyclically shifted upchirp dechirps to a single
    # tone, irrespective of the packet start phase or constant RF offset.
    width = 1 << sf
    x = signal[::2]
    n = len(x)//width
    if n < 5:
        return []
    t = np.arange(width)
    reference = np.exp(-1j*np.pi*(t*t/width-t)).astype(np.complex64)
    rows = x[:n*width].reshape(n, width)
    hits = []
    step = max(8, 131072//width)
    for i in range(0,n-4,step):
        spectrum = np.abs(np.fft.fft(rows[i:i+step+4]*reference, axis=1))**2
        total = np.cumsum(spectrum, axis=0, dtype=np.float64)
        power = total[4:].copy()
        power[1:] -= total[:-5]
        score = power.max(axis=1)/np.maximum(power.mean(axis=1), 1e-12)
        for k in np.flatnonzero(score > 9):
            hits.append(((i+int(k))*width/125000, float(score[k])))
    return hits


def main():
    import sys, json, contextlib
    from app.radio_modes import decode
    from pathlib import Path
    _, iq, rate, start, frequency = sys.argv
    try:
        with contextlib.redirect_stdout(sys.stderr):
            records = decode("LORA", Path(iq), int(rate), start, float(frequency))
    except ScanLimit:
        sys.exit(42)
    print(json.dumps(records))


if __name__ == "__main__":
    main()
