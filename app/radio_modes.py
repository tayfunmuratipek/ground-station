"""Segment-local satellite modes. Only complete images and CRC-checked LoRa frames."""
import importlib.util
import logging
import time

import numpy as np

MORSE = dict(zip((".- -... -.-. -.. . ..-. --. .... .. .--- -.- .-.. -- -. --- "
                  ".--. --.- .-. ... - ..- ...- .-- -..- -.-- --.. "
                  "----- .---- ..--- ...-- ....- ..... -.... --... ---.. ----.").split(),
                 "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"))


def complex_iq(raw):
    return raw[:, 0].astype(np.float32) + 1j * raw[:, 1].astype(np.float32)


def cw_text(raw, rate):
    # 5 ms envelope. Require clear on/off separation and plausible key timing.
    width = rate // 200
    n = len(raw) // width
    if n < 200:
        return ""
    power = (raw[:n*width].astype(np.float32)**2).reshape(n, -1).mean(axis=1)
    lo, hi = np.percentile(power, [15, 85])
    if hi <= max(4*lo, 1):
        return ""
    keyed = power > (hi+lo)/2
    # A supported dot spans at least five bins. Suppress isolated 5–10 ms
    # impulses and dropouts without changing clean dot or gap boundaries.
    keyed = np.convolve(keyed.astype(int), np.ones(5, dtype=int), mode="same") >= 3
    edges = np.flatnonzero(np.diff(keyed.astype(int), prepend=0, append=0))
    lengths = edges[1::2]-edges[::2]
    if len(lengths) < 6:
        return ""
    dot = np.percentile(lengths, 25)
    if not 5 <= dot <= 40:
        return ""
    text = code = ""
    invalid = False
    fragments = []
    for i, duration in enumerate(lengths/dot):
        if not (0.55 <= duration <= 1.5 or 2.2 <= duration <= 3.8):
            invalid = True
        code += "." if duration < 2 else "-"
        gap = (edges[2*i+2]-edges[2*i+1])/dot if i+1 < len(lengths) else 3
        if gap >= 2:
            if invalid or code not in MORSE:
                fragments.append(text.strip())
                text = ""
            else:
                text += MORSE[code] + (" " if gap >= 5 else "")
            code = ""
            invalid = False
    fragments.append(text.strip())
    return max((part for part in fragments if 5 <= len(part) <= 256), key=len, default="")


def verified(data, crc):
    return (crc is not None and len(crc) == 2 and 3 <= len(data) <= 257
            and tuple(data[-2:]) == tuple(crc))


def lora_frames(raw, rate, frequency):
    from lora_phy import LoRaReceiver
    from lora_phy.errors import LoRaPHYError
    from scipy.signal import resample_poly
    from app.lora_scan import candidates, ScanLimit
    # Rank candidate bursts across the whole recording, including boundaries.
    deadline = time.monotonic()+45
    # Leave time to decode the strongest preambles found. Previously a long
    # recording could consume the entire budget in the scan, then reject all
    # candidates without attempting a single frame.
    scan_deadline = deadline - 15
    seen = set()
    windows = {}
    for pos in range(0, len(raw), 4*rate):
        if time.monotonic() >= scan_deadline:
            break
        samples = complex_iq(raw[pos:pos+6*rate])
        if len(samples) < rate//50:
            continue
        signal = resample_poly(samples, 250000, rate)
        for sf in range(7, 13):
            if time.monotonic() >= scan_deadline:
                break
            for offset, strength in candidates(signal, sf):
                # Include preamble start and allow long SF12 payloads.
                start = max(0, int(pos/rate+offset)-1)
                key = sf, start
                windows[key] = max(strength, windows.get(key, 0))
    if not windows and time.monotonic() >= scan_deadline:
        raise ScanLimit("LoRa scan budget exhausted before a preamble was found")
    scanned = []
    for sf, start in sorted(windows, key=windows.get, reverse=True):
        if any(s == sf and a <= start and start-a <= 1 for s,a in scanned):
            continue
        if time.monotonic() > deadline:
            if seen:
                return
            raise ScanLimit("LoRa candidate budget exhausted")
        scanned.append((sf,start))
        duration = 3 + (1 << sf)*400/125000
        samples = complex_iq(raw[start*rate:int((start+duration)*rate)])
        signal = resample_poly(samples, 250000, rate)
        # Limit the more expensive second implementation to the strongest
        # two windows, preserving time for the original decoder.
        from pathlib import Path
        if len(scanned)<=2 and Path("/opt/ground-station-decoders/gr-lora-ready").is_file():
            from app.lora_scan import gr_packets
            frames = gr_packets(signal,frequency,sf,max(0.1,min(6,deadline-time.monotonic())))
            for payload in frames:
                if payload not in seen:
                    seen.add(payload)
                    yield payload, sf
            if frames:
                continue
        rx = LoRaReceiver(frequency, sf, 125000, 250000)
        try:
            packets = rx.demodulate(signal)[0]
        except LoRaPHYError:
            continue
        for symbols in packets:
            try:
                data, crc = rx.decode(symbols)
            except LoRaPHYError:
                continue
            if verified(data, crc):
                payload = bytes(data[:-2])
                if payload not in seen:
                    seen.add(payload)
                    yield payload, sf


def decode(mode, iq, rate, start, frequency, *, norad_id=None):
    raw = np.memmap(iq, dtype=np.int8, mode="r").reshape(-1, 2)
    if mode == "CW":
        import wave
        import base64
        import io

        from app.cw_continuous import (
            MAX_DURATION,
            recover_continuous,
            recovered_continuous_audio,
            trim_continuous_audio,
        )
        from app.cw_recovery import recover, recovered_audio
        from app.live_media import product_type

        if not 4000 <= rate <= 48000:
            return []

        if not rate * 2 <= len(raw) <= rate * MAX_DURATION:
            return []

        samples = complex_iq(raw)

        from app.cw_deepcw import recover_deepcw

        audio_bounds = {}
        audio_rate = rate
        approach = "cw_deepcw"
        result = None

        if importlib.util.find_spec("onnxruntime") is not None:
            try:
                recovered = recover_deepcw(samples, rate)
            except Exception:
                logging.getLogger(__name__).exception(
                    "DeepCW failed; trying the secondary Morse decoder"
                )
                recovered = None
            if recovered is None and norad_id is not None:
                from app.cw_bursts import recover_bursts
                try:
                    recovered = recover_bursts(samples, rate, norad_id, frequency)
                except Exception:
                    logging.getLogger(__name__).exception(
                        "Morse burst recovery failed; trying the secondary decoder"
                    )

            if recovered is not None and (recovered[0].get("text") or "").strip():
                result, audio = recovered
                audio_rate = 8000

        if result is None:
            approach = "cw_continuous"
            result = recover_continuous(samples, rate)

            # A long recording can yield thousands of plausible Morse
            # characters from noise when just one filter setting locks onto
            # a spur. Keep only candidates that agree across independent
            # settings; otherwise report no decoded text for this channel.
            if (result is not None and len(raw) > rate * 120
                    and result.get("agreement_sufficient") is not True):
                result = None

            if result is not None:
                audio = recovered_continuous_audio(
                    samples, rate, result
                )

                audio, audio_bounds = trim_continuous_audio(
                    audio, rate, result, padding=2.0
                )

                result = dict(result)
                result.pop("tracking_times", None)
                result.pop("tracking_frequencies", None)

            elif len(raw) <= rate * 120:
                result = recover(samples, rate)
                approach = "cw_recovery"

                if result is not None:
                    audio = recovered_audio(
                        samples, rate, result
                    )

        if result is not None:
            if audio_rate != 8000:
                from scipy.signal import resample_poly
                from math import gcd

                divisor = gcd(audio_rate, 8000)

                audio = np.clip(
                    resample_poly(
                        audio.astype(np.float32),
                        8000 // divisor,
                        audio_rate // divisor,
                    ),
                    -32767,
                    32767,
                ).astype("<i2")

            buffer = io.BytesIO()

            with wave.open(buffer, "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(8000)
                wav.writeframes(
                    audio.astype("<i2").tobytes()
                )

            data = buffer.getvalue()

            metadata = {
                "verified": False,
                "cw_recovery": result,
                "decoder_approach": approach,
                "timestamp_precision": "segment",
                "audio_source": "received_iq",
                "recording_duration_seconds": len(raw) / rate,
                **audio_bounds,
                "audio_duration_seconds": len(audio) / 8000,
                "continuous_recording": approach in ("cw_continuous", "cw_adaptive_v2", "cw_deepcw"),
            }

            if product_type(
                data,
                cw_audio=approach in ("cw_continuous", "cw_adaptive_v2", "cw_deepcw"),
            ) == "wav":
                metadata["satellite_media"] = (
                    base64.b64encode(data).decode("ascii")
                )

            captured = start
            if result.get("tracking_method") == "nominal_bursts":
                from datetime import datetime, timedelta
                captured = (datetime.fromisoformat(start) + timedelta(
                    seconds=result["audio_start_seconds"])).isoformat()
                metadata["timestamp_precision"] = "burst_window_start"
            return [{
                "message_type": "morse_candidate",
                "decode_status": "decoded",
                "captured_at": captured,
                "message_content": result["text"],
                "metadata": metadata,
            }]

        # Never replace a long recording with a short
        # fragment from the legacy envelope decoder.
        if len(raw) > rate * 120:
            return []

        text = cw_text(raw, rate)

        if not text:
            return []

        return [{
            "message_type": "morse_candidate",
            "decode_status": "decoded",
            "captured_at": start,
            "message_content": text,
            "metadata": {
                "verified": False,
                "decoder_approach": "cw_envelope_fallback",
                "continuous_recording": False,
            },
        }]

    if mode == "LORA":
        return [{"message_type":"lora_frame", "captured_at":start, "payload_hex":payload.hex(),
                 "message_content":f"LoRa SF{sf}, {len(payload)} bytes",
                 "metadata":{"crc_valid":True, "sf":sf, "bandwidth_hz":125000,
                             "length":len(payload)}} for payload,sf in lora_frames(raw,rate,frequency)]
    if mode != "SSTV":
        raise ValueError("Unsupported mode")
    import sstv
    from app.frame_tools import fm_audio
    from app.live_media import collect
    wav = iq.with_suffix(".wav")
    pcm = iq.with_suffix(".i16")
    (raw.astype("<i2") * 256).tofile(pcm)
    fm_audio(pcm, rate, wav)
    out = iq.parent / "images"
    out.mkdir()
    from app.image_products import credible_sstv
    modes = {}
    for i, image in enumerate(sstv.decode_from_wav(str(wav))):
        selected = image.info.get("sstv_mode")
        if selected and credible_sstv(image) and image.size == (selected.image_width, selected.image_height):
            path = out / f"{i}.png"
            image.save(path)
            import hashlib
            modes[hashlib.sha256(path.read_bytes()).hexdigest()] = str(selected)
    results = collect(out, start)
    for result in results:
        result["metadata"]["sstv_mode"] = modes[result["message_content"].split()[-1]]
    return results


def available(protocol):
    return all(importlib.util.find_spec(name) is not None for name in {
        "LORA": ("lora_phy", "scipy"), "CW": ("scipy",), "SSTV": ("sstv", "PIL", "scipy"),
    }[protocol])
