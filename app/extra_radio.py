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
        raw = np.memmap(iq, dtype="i1", mode="r").reshape(-1,2)
        root = Path("/var/lib/ground-station/audio-review")
        root.mkdir(mode=0o700, exist_ok=True)
        mode = context["modulation"]
        for side in (("USB","LSB") if mode=="SSB" else (mode,)):
            y = audio(raw, rate, side)
            scale = np.percentile(abs(y), 99.9)
            from app.content import voice_candidate
            if scale < 1e-5 or not voice_candidate(y):
                continue
            pcm = np.clip(y * (25000/scale), -32767,32767).astype("<i2")
            name = f"iq-{int(context['capture_segment_id'])}-{int(context['norad_id'])}-{int(context['frequency_hz'])}-{side}.wav"
            with wave.open(str(root/name), "wb") as w:
                w.setparams((1,2,8000,0,"NONE","NONE"))
                w.writeframes(pcm.tobytes())
            logging.info("Unverified audio for review: %s", name)
        total = 0
        for path in sorted(root.glob("iq-*.wav"), key=lambda p:p.stat().st_mtime, reverse=True):
            if re.fullmatch(r'iq-\d+-\d+-\d+-(?:FM|NFM|USB|LSB)\.wav', path.name):
                total += path.stat().st_size
                if total > 128*1024**2:
                    path.unlink()
        context["_no_output"] = "Unverified audio for review" if any(root.glob(
            f"iq-{int(context['capture_segment_id'])}-*.wav")) else "Silent audio channel"
        return []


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
            decoder=Audio(doppler_at=doppler_at), metadata={"version": "1"}))
    for engine, modes, rates in [("direwolf", {"AFSK","FSK","GFSK","GMSK","MSK"},{1200,4800,9600}),
                                  ("multimon-ng",{"AFSK"},{2400})]:
        registry.register(DecoderDefinition(engine, protocols={"AX25"}, modulations=modes,
            supported_symbol_rates=rates, data_formats={"SSDV","APRS"},
            available=bool(shutil.which("atest" if engine=="direwolf" else engine)),
            decoder=Packet(doppler_at=doppler_at),metadata={"version":"1"}))
