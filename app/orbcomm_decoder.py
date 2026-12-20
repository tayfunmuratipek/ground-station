"""Receive ORBCOMM SDPSK and expose validated ephemeris, not network traffic."""
from collections import defaultdict
from datetime import datetime, timedelta
import math

from app.decoder_registry import DecoderDefinition


# Scheduled spacecraft are candidates, not verified transmitter identities.
# FM112 and FM116 can share this channel, so publication uses the RF ID.
TESTED_CHANNELS = {
    40086: (137250000,),
    41179: (137287500, 137740000),
    41182: (137287500,),
    41183: (137287500,),
    41184: (137662500, 137800000),
    41185: (137662500, 137800000),
    41187: (137460000, 137712500),
    41188: (137460000, 137712500),
    41189: (137800000, 137662500),
}


def orbcomm_frequency(norad, frequency):
    for nominal in TESTED_CHANNELS.get(norad, ()):
        if abs(frequency - nominal) <= 25 or frequency == nominal + 500 and nominal % 1000 == 500:
            return nominal
    return None


def supports_orbcomm(norad, frequency):
    return orbcomm_frequency(norad, frequency) is not None


BAUD = 4800
RATE = 48_000
HEADERS = (0x65, 0x1A, 0x1B, 0x1C, 0x1D, 0x1E, 0x1F, 0x22)
FRAME_BITS = 96


def find_frames(bits, order):
    import numpy as np

    short = np.zeros(256, dtype=bool)
    short[list(HEADERS)] = True
    short[0x1F] = False
    for bit_offset in range(8):
        packed = np.packbits(bits[bit_offset:], bitorder=order)
        for length in (12, 24):
            if len(packed) < length:
                continue
            windows = np.lib.stride_tricks.sliding_window_view(packed, length)
            mask = windows[:, 0] == 0x1F if length == 24 else (
                short[windows[:, 0]]
            )
            indices = np.flatnonzero(mask)
            candidates = windows[indices].astype(np.uint32)
            weights = np.arange(length, 0, -1, dtype=np.uint32)
            good = (candidates.sum(axis=1) % 256 == 0) & (
                (candidates * weights).sum(axis=1) % 256 == 0
            )
            for index in indices[good]:
                yield bit_offset + index * 8, windows[index].tobytes()


def decode(samples, input_rate, *, fast=False):
    import numpy as np

    spectrum = np.fft.fft(samples)
    bins = np.fft.fftfreq(len(samples), 1 / input_rate)
    output_length = len(samples) * RATE // input_rate
    spacing = input_rate / len(samples)
    best = []
    winning_parameters = None
    carrier_trials = (0, *(sign * offset for offset in range(500, 4001, 500) for sign in (-1, 1)))
    if fast:
        carrier_trials = (0, -1500, 1500, -3000, 3000)
    transition = np.clip((5_200 - abs(bins)) / 1_600, 0.0, 1.0)
    for carrier in carrier_trials:
        carrier_bin = round(carrier / spacing)
        filtered = np.roll(spectrum, -carrier_bin) * transition
        resized = np.concatenate((filtered[:output_length // 2], filtered[-output_length // 2:]))
        baseband = np.fft.ifft(resized)
        for phase in (range(0, 10, 2) if fast else range(RATE // BAUD)):
            symbols = baseband[phase::RATE // BAUD]
            differential = symbols[1:] * np.conj(symbols[:-1])
            bits = differential.imag > 0
            for polarity in (False, True):
                for order in ("little", "big"):
                    aligned = defaultdict(list)
                    for bit_index, frame in find_frames(bits ^ polarity, order):
                        aligned[bit_index % FRAME_BITS].append((bit_index, frame))
                    group = max(aligned.values(), key=len, default=[])
                    if len(group) > len(best):
                        winning_parameters = (carrier, phase, polarity, order)
                        best = group
        if len(best) >= 20 and any(frame[0] == 0x1F for _, frame in best):
            break
    return best, winning_parameters



def orbit_fields(frame):
    if len(frame) != 24 or frame[0] != 0x1F:
        return None
    if sum(frame) % 256 or sum(i*b for i, b in enumerate(frame)) % 256:
        return None
    data = frame[2:22][::-1].hex()
    week = int(data[:4], 16)
    seconds = int(data[4:10], 16)
    if seconds >= 604800:
        return None
    values = []
    for offset in range(10, 40, 5):
        word = data[offset:offset + 5]
        values.append(int(word[0], 16) * 65536 + int(word[1:3], 16) * 256 + int(word[3:5], 16))
    vz, vy, vx = [(2 * n / 1048576 - 1) * 7700 for n in values[:3]]
    z, y, x = [(2 * n / 1048576 - 1) * 8378155 for n in values[3:]]

    # Conservative radial velocity bound for the near-circular constellation.
    if abs(x*vx + y*vy + z*vz) > 1000 * math.hypot(x, y, z):
        return None
    radius = math.hypot(x, y)
    a, e2 = 6378137.0, 0.0066943799901413165
    latitude = math.atan2(z, radius * (1 - e2))
    for _ in range(10):
        curvature = a / math.sqrt(1 - e2 * math.sin(latitude) ** 2)
        latitude = math.atan2(z + e2 * curvature * math.sin(latitude), radius)
    altitude = (radius / math.cos(latitude) - curvature) / 1000
    speed = math.hypot(vx, vy, vz) / 1000
    if not (300 <= altitude <= 1200 and 5 <= speed <= 9):
        return None
    return {
        "type": "orbcomm_ephemeris",
        "satellite_id": f"0x{frame[1]:02X}",
        "gps_week": week,
        "gps_seconds_of_week": seconds,
        "latitude_deg": round(math.degrees(latitude), 5),
        "longitude_deg": round(math.degrees(math.atan2(y, x)), 5),
        "altitude_km": round(altitude, 3),
        "speed_km_s": round(speed, 4),
    }


def orbit_summary(fields):
    return (
        f"Satellite-reported position: {fields['latitude_deg']:.5f}°, "
        f"{fields['longitude_deg']:.5f}°. Altitude: {fields['altitude_km']:.1f} km. "
        f"Earth-fixed speed: {fields['speed_km_s']:.3f} km/s."
    )


def orbit_messages(samples, sample_rate, started_at, *, fast=False):
    frames, _ = decode(samples, sample_rate, fast=fast)
    if len(frames) < 3:
        return []
    sync_ids = {frame[3] for _, frame in frames if frame[0] == 0x65}
    messages = []
    for index, frame in sorted(frames):
        fields = orbit_fields(frame)
        if fields is None or frame[1] not in sync_ids:
            continue
        messages.append({
            "captured_at": started_at + timedelta(seconds=index / BAUD),
            "message_type": "orbcomm_ephemeris",
            "message_content": orbit_summary(fields),
            "payload_hex": frame.hex(),
            "metadata": {"orbcomm_ephemeris": fields},
            "decode_status": "decoded",
        })
    return messages


class OrbcommDecoder:
    def __init__(self, doppler_at):
        self.doppler_at = doppler_at

    def __call__(self, chunks, context):
        import numpy as np
        from app.iq_channelizer import IQChannelizer

        recording = context["iq_recording"]
        metadata = recording["metadata"]
        rate = int(metadata["sample_rate_hz"])
        if metadata["sample_format"] != "ci8_interleaved" or rate < RATE:
            raise ValueError("ORBCOMM requires signed IQ at 48 kS/s or higher")
        started = datetime.fromisoformat(metadata["started_at"])
        duration = recording["file_size_bytes"] / (rate * 2)
        frequency = float(context["frequency_hz"])
        offsets = [*range(0, math.ceil(duration), 2), duration]
        track = [
            [offset, self.doppler_at(
                context["norad_id"], frequency, started + timedelta(seconds=offset)
            )["doppler_shift_hz"]]
            for offset in offsets
        ]
        factor = next(value for value in range(rate // RATE, 0, -1) if rate % value == 0)
        channel = IQChannelizer(
            rate, frequency - float(metadata["center_frequency_hz"]), 16_000,
            factor, doppler_track=track,
        )
        from app.orbcomm_recovery import recover
        from app.orbcomm_validation import merge
        import time

        counts = context.setdefault("_frame_counts", {})
        start_clock = time.monotonic()
        size = recording["file_size_bytes"]
        raw = bytearray()

        def tee():
            for chunk in chunks:
                if size <= 32*1024**2 and duration <= 65 and len(raw)+len(chunk) <= size:
                    raw.extend(chunk)
                yield chunk

        blocks = (chunk[offset:offset + 65536] for chunk in tee()
                  for offset in range(0, len(chunk), 65536))
        data = np.frombuffer(b"".join(channel.convert_chunks(blocks)), dtype=np.int8).reshape(-1, 2)
        baseline = orbit_messages(data[:, 0] + 1j * data[:, 1], channel.output_rate_hz, started)
        counts["baseline"] = len(baseline)
        elapsed = time.monotonic()-start_clock
        profiles = [("tracked", baseline)]
        busy = context.get("orbcomm_busy", False)
        # Limit extra wall time using this machine's measured baseline and IQ duration.
        budget = min(6 if busy else 15, duration-elapsed, max(6, elapsed*.6))
        # On Pi 4 startup + the first stationary trial exceeded three seconds.
        # Allow a short isolated recording one trial even with slow startup.
        if not busy and 8 <= duration <= 12:
            budget = max(8, budget)
        if len(raw) == size and channel.output_rate_hz <= 96000 and budget > 0:
            spec = dict(rate=rate, offset=channel.offset_hz, factor=factor,
                        started=started.isoformat(), track=track, limit=1 if busy or duration <= 12 else 12)
            profiles.extend(recover(raw, spec, budget, counts))
        else:
            counts["recovery_skipped"] = 1
        counts.setdefault("recovery_trials", 0)
        result = merge(profiles, counts)
        counts["accepted"] = len(result)
        return result


def register_orbcomm_decoder(registry, *, doppler_at):
    return registry.register(DecoderDefinition(
        name="orbcomm", protocols={"ORBCOMM"}, modulations={"SDPSK"},
        supported_symbol_rates={4800}, supported_norad_ids=set(TESTED_CHANNELS),
        available=True, decoder=OrbcommDecoder(doppler_at), metadata={"version": "1"},
    ))
