"""Recover short Doppler-corrected beacons missed by a full-pass line fit."""
import numpy as np
from scipy.signal import resample_poly
from math import gcd

from app.cw_deepcw import RATE, prepare_audio, decode_audio, VERSION, UPSTREAM_COMMIT
from app.eqsl import CARRIERS, cw_identity, candidate


def recover_bursts(iq, rate, norad, frequency):
    call = CARRIERS.get(norad, {}).get(frequency)
    if norad not in (68792, 68797, 68798) or not call:
        return None
    if rate != RATE:
        d = gcd(rate, RATE)
        iq = resample_poly(iq, RATE // d, rate // d)
    # Use short time slices rather than following the strongest moving
    # interferer over the entire pass. Only inspect the nominal +/- 140 Hz.
    candidates = []
    width = RATE // 10
    taper = np.hanning(width)
    for start in range(0, len(iq) // RATE - 5, 10):
        block = iq[start*RATE:(start+16)*RATE]
        rows = block[:len(block)//width*width].reshape(-1, width)
        power = np.mean(abs(np.fft.fft(rows*taper, axis=1))**2, axis=0)
        k = int(np.argmax(power[np.arange(-14, 15)])) - 14
        floor = np.median(power)
        if floor > 0 and power[k] > 4 * floor:
            candidates.append((float(power[k]/floor), start, k*10))

    hits = []
    for _, start, hz in sorted(candidates, reverse=True)[:8]:
        if any(abs(start - t) < 16 for t, _, _ in hits):
            continue
        block = iq[start*RATE:(start+16)*RATE]
        audio = prepare_audio(block * np.exp(-2j*np.pi*hz*np.arange(len(block))/RATE))
        text = decode_audio(audio)
        if call in text.split() or (norad == 68797 and cw_identity(norad, frequency, text)):
            hits.append((start, hz, text))
    hits.sort()
    text = ' '.join(s for _, _, s in hits)
    bursts = [dict(start_seconds=t, offset_hz=f, text=s) for t, f, s in hits]
    if not hits or not candidate(
        dict(norad_id=norad, frequency_hz=frequency),
        dict(text=text, tracking_method="nominal_bursts", frequency_hz=frequency, bursts=bursts),
    ):
        return None
    # Retain continuous audio, including the gaps. Never splice payload
    # fragments into a packet or fill missing symbols.
    first, hz, _ = hits[0]
    last = min(len(iq), (hits[-1][0]+16)*RATE)
    block = iq[first*RATE:last]
    audio = prepare_audio(block * np.exp(-2j*np.pi*hz*np.arange(len(block))/RATE))
    return dict(text=text, decoder_version=VERSION, model='DeepCW-narrow',
                model_revision=UPSTREAM_COMMIT, recovery_method='deepcw_narrow',
                tracking_method='nominal_bursts', frequency_hz=frequency,
                recording_duration_seconds=len(iq)/RATE, audio_start_seconds=first,
                audio_end_seconds=last/RATE, audio_offset_hz=hz,
                bursts=bursts,
                partial=True, verified=False, agreement_sufficient=False), audio
