"""Bounded ORBCOMM recovery in the stationary receiver frequency reference."""
from datetime import datetime, timedelta
import math


class ComplexNotch:
    def __init__(self, hz, width, rate):
        import numpy as np
        if not (0 < width < rate/4 and abs(hz) < rate/2):
            raise ValueError("Invalid notch")
        pole = math.exp(-math.pi * width / rate)
        z = np.exp(2j * np.pi * hz / rate)
        self.b = np.array([1, -z]) * ((1+pole)/2)
        self.a = [1, -z*pole]
        self.state = np.zeros(1, complex)

    def apply(self, samples):
        from scipy.signal import lfilter
        result, self.state = lfilter(self.b, self.a, samples, zi=self.state)
        return result


def detect(samples, rate):
    import numpy as np
    from scipy.ndimage import median_filter
    from scipy.signal import find_peaks
    n = 4096
    if len(samples) < 8*n:
        return []
    starts = np.linspace(0, len(samples)-n, min(32, len(samples)//n), dtype=int)
    blocks = np.stack([samples[i:i+n] for i in starts])
    power = abs(np.fft.fftshift(np.fft.fft(blocks*np.hanning(n)), axes=1))**2
    average = 10*np.log10(power.mean(axis=0)+1e-18)
    floor = median_filter(average, size=81)
    peaks, props = find_peaks(average, prominence=12, width=(0, 100*n/rate))
    candidates = []
    for i, p in enumerate(peaks):
        hz = (p-n//2)*rate/n
        if abs(hz) > 7200 or average[p]-floor[p] < 12:
            continue
        if np.mean(power[:, p] > 10**((floor[p]+8)/10)) < .75:
            continue
        candidates.append((props["prominences"][i], hz))
    return [hz for _, hz in sorted(candidates, reverse=True)[:2]]


def filter_channel(samples, rate, peaks, width, track=None):
    import numpy as np
    filters = [ComplexNotch(hz, width, rate) for hz in peaks]
    result = np.empty(len(samples), dtype=np.complex64)
    for i in range(0, len(samples), 65536):
        block = samples[i:i+65536]
        for notch in filters:
            block = notch.apply(block)
        if track is not None:
            seconds = (i+np.arange(len(block)))/rate
            block = block*np.exp(-2j*np.pi*track.phase_cycles(seconds))
        result[i:i+len(block)] = block
    return result


def alternatives(samples, rate, track):
    from app.iq_channelizer import DopplerTrack
    yield "zero", samples
    peaks = detect(samples, rate)
    if peaks:
        doppler = DopplerTrack(track)
        for width, correction in ((120, None), (120, doppler), (60, None), (240, None)):
            mode = "tracked" if correction else "zero"
            label = f"{mode}-{width}Hz-{','.join(str(round(x)) for x in peaks)}"
            yield label, filter_channel(samples, rate, peaks, width, correction)


def windows(size, rate, seconds):
    length = seconds*rate
    if size <= length:
        return
    last = size-length
    for start in range(0, last, length//2):
        yield start, start+length
    yield last, size


def trials(samples, rate, track):
    # First try the full stationary channel, then a targeted notch if present.
    modes = alternatives(samples, rate, track)
    name, data = next(modes)
    yield name, data, 0
    name, data = next(modes, (name, data))
    if name != "zero":
        yield name, data, 0
    for seconds in (10, 20):
        ranges = list(windows(len(data), rate, seconds))
        # Sample across the pass even when time is short.
        for start, end in ranges[::2]+ranges[1::2]:
            yield f"{name}@{start}+{end-start}", data[start:end], start
        extra = next(modes, None)
        if extra:
            yield extra[0], extra[1], 0
    for name, data in modes:
        yield name, data, 0


def worker():
    import json
    import os
    import sys
    import numpy as np
    from app.iq_channelizer import IQChannelizer
    from app.orbcomm_decoder import orbit_messages

    try:
        os.nice(10)
    except PermissionError:
        pass  # Some hosts prohibit changing scheduling priority.
    spec = json.loads(sys.stdin.buffer.readline())
    started = datetime.fromisoformat(spec["started"])
    channel = IQChannelizer(spec["rate"], spec["offset"], 16000, spec["factor"])
    chunks = iter(lambda: sys.stdin.buffer.read(65536), b"")
    raw = np.frombuffer(b"".join(channel.convert_chunks(chunks)), np.int8).reshape(-1, 2)
    samples = raw[:, 0].astype(np.complex64)
    samples.imag = raw[:, 1]
    rate = channel.output_rate_hz
    for i, (name, data, start) in enumerate(trials(samples, rate, spec["track"])):
        rows = orbit_messages(data, rate, started+timedelta(seconds=start/rate), fast=True)
        print(json.dumps([name, rows], default=str), flush=True)
        if i+1 >= spec["limit"]:
            break


def recover(raw, spec, budget, counts):
    import json
    import os
    import subprocess
    import sys
    if not raw or budget <= 0:
        return []
    env = dict(os.environ, OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
    try:
        proc = subprocess.run([sys.executable, "-m", "app.orbcomm_recovery"],
                              input=json.dumps(spec).encode()+b"\n"+raw,
                              stdout=subprocess.PIPE, timeout=budget, env=env)
        output = proc.stdout
        if proc.returncode:
            counts["recovery_error"] = 1
    except subprocess.TimeoutExpired as exc:
        # subprocess.run kills and waits for the worker. Use completed lines only.
        output = exc.stdout or b""
        counts["recovery_timeout"] = 1
    except OSError:
        counts["recovery_error"] = 1
        return []
    profiles = []
    for line in output.split(b"\n")[:-1]:
        try:
            name, rows = json.loads(line)
            for row in rows:
                row["captured_at"] = datetime.fromisoformat(row["captured_at"])
        except (ValueError, KeyError, TypeError):
            counts["recovery_error"] = 1
            continue
        profiles.append((name, rows))
    counts["recovery_trials"] = len(profiles)
    return profiles


if __name__ == "__main__":
    worker()
