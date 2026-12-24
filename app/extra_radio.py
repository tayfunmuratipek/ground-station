"""Secondary receivers for already tuned, Doppler-corrected channels."""
import logging
from pathlib import Path
import re
import shutil
import subprocess
import wave

import numpy as np

from app import frame_tools
from app.ax25_telemetry import information, numeric_telemetry, aprs_local
from app.special_decoders import ChannelDecoder
from app.decoder_registry import DecoderDefinition


def audio(raw, rate, mode):
    from scipy.signal import resample_poly, butter, sosfilt
    x = raw[:, 0].astype(np.float32) + 1j*raw[:, 1].astype(np.float32)
    if mode in ("FM", "NFM"):
        y = np.angle(x[1:] * x[:-1].conj())
    elif mode in ("USB", "LSB"):
        # Translate the desired sideband to zero, reject the mirror, then restore audio.
        shift = 1600 if mode == "USB" else -1600
        osc = np.exp(-2j*np.pi*shift/rate*np.arange(len(x)))
        y = (sosfilt(butter(8, 1350, fs=rate, output="sos"), x*osc)*osc.conj()).real
    else:
        raise ValueError("Unknown sideband")
    y = resample_poly(y, 8000, rate)
    y = sosfilt(butter(4, [250,3200], fs=8000, btype="bandpass", output="sos"), y)
    return y


class Audio(ChannelDecoder):

    def process(self, iq, rate, start, context):
        import base64
        import io

        from app.audio_analysis import analyze_recordings
        from app.cw_recovery import trim_morse_audio
        from app.cw_bursts import burst_timestamp
        from app.live_media import product_type

        raw = np.memmap(
            iq, dtype="i1", mode="r"
        ).reshape(-1, 2)

        mode = context["modulation"]
        sides = ("USB", "LSB") if mode == "SSB" else (mode,)
        candidates = []

        for side in sides:
            y = audio(raw, rate, side)

            if len(y) < 16000:
                continue

            if not np.isfinite(y).all():
                continue

            scale = float(np.percentile(np.abs(y), 99.9))

            if scale < 1e-5:
                continue

            for analysis in analyze_recordings(y, 8000):

                if not analysis.get("publish_candidate"):
                    continue

                kind = analysis["classification"]

                if kind not in (
                    "morse_candidate",
                    "speech_candidate",
                    "modulated_signal_candidate",
                ):
                    continue

                selected_audio = y
                captured_at = start
                timestamp_precision = "segment"

                if kind == "morse_candidate":
                    recovery = analysis["cw_recovery"]

                    selected_audio = trim_morse_audio(
                        y, 8000, recovery
                    )

                    captured_at = burst_timestamp(
                        start, recovery["start_seconds"]
                    )

                    timestamp_precision = "estimated_burst"

                selected_scale = float(
                    np.percentile(np.abs(selected_audio), 99.9)
                )

                if selected_scale < 1e-5:
                    continue

                pcm = np.clip(
                    selected_audio * (25000 / selected_scale),
                    -32767,
                    32767,
                ).astype("<i2")

                buffer = io.BytesIO()

                with wave.open(buffer, "wb") as w:
                    w.setparams((1, 2, 8000, 0, "NONE", "NONE"))
                    w.writeframes(pcm.tobytes())

                data = buffer.getvalue()

                if product_type(data) != "wav":
                    continue

                metadata = {
                    "verified": False,
                    "audio_analysis": analysis,
                    "audio_source": "received_iq",
                    "audio_sideband": side,
                    "timestamp_precision": timestamp_precision,
                    "satellite_media": base64.b64encode(data).decode("ascii"),
                }

                if kind == "morse_candidate":
                    recovery = analysis["cw_recovery"]
                    metadata["cw_recovery"] = recovery
                    content = recovery["text"]

                    score = (
                        3,
                        len(content),
                        recovery.get("support_count", 0),
                        recovery.get("score", 0),
                    )

                else:
                    content = {
                        "speech_candidate": "Possible voice transmission",
                        "modulated_signal_candidate": "Modulated audio signal",
                    }[kind]

                    score = (
                        2 if kind == "speech_candidate" else 1,
                        analysis.get("structured_seconds", 0),
                        analysis.get("activity_contrast_db", 0),
                        0,
                    )

                candidates.append((
                    score,
                    {
                        "captured_at": captured_at,
                        "message_type": (
                            "morse_candidate"
                            if kind == "morse_candidate"
                            else "audio_candidate"
                        ),
                        "decode_status": "decoded",
                        "message_content": content,
                        "metadata": metadata,
                    },
                ))

        if not candidates:
            context["_no_output"] = "No meaningful audio detected"
            return []

        morse = [
            item for item in candidates
            if item[1]["message_type"] == "morse_candidate"
        ]

        if morse:
            accepted = []

            for score, message in sorted(
                morse, key=lambda item: item[0], reverse=True
            ):
                recovery = message["metadata"]["cw_recovery"]

                duplicate = False

                for previous in accepted:
                    other = previous["metadata"]["cw_recovery"]

                    overlap = max(
                        0,
                        min(
                            recovery["end_seconds"],
                            other["end_seconds"],
                        ) - max(
                            recovery["start_seconds"],
                            other["start_seconds"],
                        ),
                    )

                    shorter = min(
                        recovery["end_seconds"]
                        - recovery["start_seconds"],
                        other["end_seconds"]
                        - other["start_seconds"],
                    )

                    carrier = recovery.get(
                        "tracking_center_hz",
                        recovery.get("carrier_offset_hz"),
                    )

                    other_carrier = other.get(
                        "tracking_center_hz",
                        other.get("carrier_offset_hz"),
                    )

                    same_carrier = (
                        carrier is None
                        or other_carrier is None
                        or abs(carrier - other_carrier) <= 100
                    )

                    if (
                        shorter > 0
                        and overlap / shorter >= 0.7
                        and same_carrier
                    ):
                        duplicate = True
                        break

                if not duplicate:
                    accepted.append(message)

            return sorted(
                accepted,
                key=lambda message: message["captured_at"],
            )

        best = max(candidates, key=lambda item: item[0])[1]

        logging.info(
            "Audio candidate: NORAD=%s classification=%s sideband=%s",
            context.get("norad_id"),
            best["metadata"]["audio_analysis"]["classification"],
            best["metadata"]["audio_sideband"],
        )

        return [best]



def multimon(wav, baud):
    from scipy.signal import resample_poly
    exe = shutil.which("multimon-ng")
    if not exe or baud not in (1200,2400) or not wav.exists():
        return []
    with wave.open(str(wav)) as f:
        pcm = np.frombuffer(f.readframes(f.getnframes()),dtype="<i2")
        buf = resample_poly(pcm.astype(np.float32),22050,f.getframerate())
    modes = ["-a","AFSK1200"] if baud==1200 else ["-a","AFSK2400","-a","AFSK2400_2","-a","AFSK2400_3"]
    result = subprocess.run([exe,"-q","-A","-t","raw",*modes,"-"],
                            input=np.clip(buf,-32768,32767).astype("<i2").tobytes(),
                            capture_output=True, timeout=20, check=True)
    records = []
    for line in result.stdout.splitlines():
        # Require a full monitor-format packet, never treat tool diagnostics as a frame.
        m = re.fullmatch(rb'(?:APRS: ?)?([A-Z0-9]{1,6}(?:-\d{1,2})?)>([A-Z0-9*,\-]{1,90}):([ -~]{1,256})',line)
        if m:
            records.append((m[1].decode(),m[3]))
    return records


def afsk_fallback(pcm, rate, context, start):
    baud = int(float(context.get("symbol_rate") or 0))
    if context["modulation"]!="AFSK" or baud not in (1200,2400):
        return []
    wav = pcm.with_suffix(".wav")
    if not wav.exists():
        frame_tools.fm_audio(pcm,rate,wav)
    result = []
    for call, body in multimon(wav,baud):
        if baud==1200:
            context["_fallback_engine"]="multimon-ng"
        fields = numeric_telemetry(b"\x03\xf0"+body)
        result.append(dict(message_type="aprs_telemetry" if fields else "aprs_text",
                           message_content=body.decode(), captured_at=start,
                           metadata=dict(engine="multimon-ng", source=call,aprs_telemetry=fields,**aprs_local(b"\x03\xf0"+body))))
    return result


class Packet(ChannelDecoder):
    def process(self, iq, rate, start, context):
        pcm = iq.with_suffix(".i16")
        with iq.open("rb") as source, pcm.open("wb") as dest:
            from app.iq_format_converter import IQFormatConverter
            for block in iter(lambda:source.read(1<<20),b""):
                dest.write(IQFormatConverter.convert_chunk(block))
        messages = []
        for frame in frame_tools.direwolf(pcm,rate,context,20):
            info = information(frame)
            if info is None:
                continue
            fields = numeric_telemetry(info)
            content = info[2:].decode("ascii","replace") if info.startswith(b"\x03\xf0") else frame.hex()
            messages.append(dict(message_type="aprs_telemetry" if fields else "kiss_frame",
                                 captured_at=start, payload_hex=frame.hex(), message_content=content,
                                 metadata=dict(engine="direwolf",aprs_telemetry=fields,**aprs_local(info))))
        frame_tools.enrich(messages,None,context["norad_id"])
        from app.ssdv import extend
        extend(messages,context,start)
        return messages or afsk_fallback(pcm,rate,context,start)


def register_extra(registry, doppler_at, *, audio_review_enabled=False):
    if audio_review_enabled is True:
        registry.register(DecoderDefinition(
            "audio", protocols={"AUDIO"},
            modulations={"FM", "NFM", "USB", "LSB", "SSB"}, available=True,
            decoder=Audio(doppler_at=doppler_at), metadata={"version": "2"}))
    for engine, modes, rates in [("direwolf", {"AFSK","FSK","GFSK","GMSK","MSK"},{1200,4800,9600}),
                                  ("multimon-ng",{"AFSK"},{2400})]:
        registry.register(DecoderDefinition(engine, protocols={"AX25"}, modulations=modes,
            supported_symbol_rates=rates, data_formats={"SSDV","APRS"},
            available=bool(shutil.which("atest" if engine=="direwolf" else engine)),
            decoder=Packet(doppler_at=doppler_at),metadata={"version":"1"}))
