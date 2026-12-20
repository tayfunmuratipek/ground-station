"""Optional Pi acceleration, using the existing filter and Doppler track."""
import ctypes as c
from functools import lru_cache
from itertools import chain
from pathlib import Path
import numpy as np


@lru_cache(maxsize=1)
def library():
    try:
        lib = c.CDLL(str(Path(__file__).with_name('_iq_fast_v1.so')))
        lib.mix_iq.argtypes = [c.c_void_p, c.c_void_p, c.c_size_t] + [c.c_double]*3
        lib.decimate_iq.argtypes = [c.c_void_p]*2 + [c.c_size_t]*3 + [c.c_void_p]
        lib.mix_iq.restype = lib.decimate_iq.restype = None
        return lib
    except (OSError, AttributeError):
        return None


def convert(channel, chunks, lib):
    rate = channel.sample_rate_hz
    step = channel.offset_hz / rate
    track = channel.doppler_track
    taps = np.ascontiguousarray(channel.taps, dtype=np.float32)
    history = np.zeros(len(taps)-1, dtype=np.complex64)
    stride = channel.decimation
    done = 0
    for chunk in chain(chunks, (None,)):
        if chunk is None:
            n = channel.delay
            block = np.zeros(len(history)+n, dtype=np.complex64)
        else:
            raw = np.frombuffer(chunk, dtype=np.int8).reshape(-1, 2)
            n = len(raw)
            if not n:
                continue
            block = np.empty(len(history)+n, dtype=np.complex64)
            if track is not None:
                track.require_coverage((done+n-1)/rate)
            pos = 0
            while pos < n:
                end = n
                phase = (done+pos)*step % 1
                speed, accel = step, 0.
                if track is not None:
                    t = (done+pos)/rate
                    k = int(np.searchsorted(track.seconds[1:-1], t, side='right'))
                    dt = t-track.seconds[k]
                    slope = track.slopes[k]
                    phase += track.cycles[k]+dt*(track.shifts[k]+.5*dt*slope)
                    speed += (track.shifts[k]+dt*slope)/rate
                    accel = slope/(rate*rate)
                    end = min(n, max(pos+1, int(np.ceil(track.seconds[k+1]*rate))-done))
                lib.mix_iq(raw[pos:].ctypes.data, block[len(history)+pos:].ctypes.data,
                           end-pos, phase, speed, accel)
                pos = end
        block[:len(history)] = history
        first = max(channel.delay-done, (channel.delay-done) % stride)
        count = len(range(first, n, stride))
        if count:
            result = np.empty((count, 2), dtype=np.float32)
            lib.decimate_iq(block[first:].ctypes.data, taps.ctypes.data, len(taps),
                            stride, count, result.ctypes.data)
            yield np.clip(np.rint(result), -128, 127).astype(np.int8).tobytes()
        history = block[-len(history):].copy()
        done += n
