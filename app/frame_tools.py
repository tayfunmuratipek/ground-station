"""Secondary AX.25 reception and bounded local SatYAML telemetry extraction."""
import json
import logging
import math
from pathlib import Path
import re
import subprocess
import sys
import wave


def hex_frames(output):
    frame = bytearray()
    for line in output.splitlines() + [""]:
        match = re.fullmatch(r' +([0-9a-fA-F]{3,4}):  (.*)', line)
        if match and int(match[1], 16) == len(frame):
            part = match[2].split("  ", 1)[0].strip()
            if re.fullmatch(r'[\da-fA-F]{2}(?: [\da-fA-F]{2}){0,15}', part):
                frame.extend(bytes.fromhex(part))
                continue
        if 16 <= len(frame) <= 2048:
            yield bytes(frame)
        frame.clear()


def fm_audio(path, rate, target):
    import numpy as np
    from scipy.signal import resample_poly
    raw = np.memmap(path, dtype="<i2", mode="r").reshape(-1, 2)
    with wave.open(str(target), "wb") as wav:
        wav.setparams((1, 2, 48000, 0, "NONE", "NONE"))
        last = 0j
        for start in range(0, len(raw), rate):
            block = raw[start:start+rate]
            iq = block[:, 0].astype(np.float32) + 1j * block[:, 1].astype(np.float32)
            audio = np.angle(iq * np.conj(np.r_[last, iq[:-1]]))
            last = iq[-1]
            pcm = resample_poly(audio, 48000, rate) * (rate / (2 * math.pi * 10000)) * 30000
            wav.writeframes(np.clip(pcm, -32767, 32767).astype("<i2").tobytes())


def direwolf(path, rate, context, timeout):
    baud = int(float(context.get("symbol_rate") or 0))
    mode = context["modulation"]
    if not ((baud == 1200 and mode == "AFSK") or
            (baud == 9600 and mode in {"FSK", "GFSK", "GMSK", "MSK"})):
        return []
    if not Path("/usr/bin/atest").is_file():
        return []
    context["_fallback_engine"] = "direwolf"
    target = path.with_suffix(".wav")
    fm_audio(path, rate, target)
    run = subprocess.run(["/usr/bin/atest", "-F", "0", "-h", "-B", str(baud), str(target)],
                         capture_output=True, timeout=min(timeout, 30), check=True)
    return list(hex_frames(run.stdout.decode(errors="replace")))


def measurements(obj, prefix="", depth=0):
    if not isinstance(obj, dict) or depth > 5:
        return
    for key, value in obj.items():
        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,30}', str(key)):
            continue
        name = prefix + key
        if isinstance(value, dict):
            yield from measurements(value, name + ".", depth+1)
        elif (type(value) in (float, int) and abs(value) < 1e10 and
              re.search("temp|volt|current|batt|power|uptime|rssi|solar", key, re.I)):
            yield name, value


def enrich(messages, parser):
    if not messages or not parser or parser in ("ax25", "csp"):
        return
    try:
        run = subprocess.run(["/usr/bin/python3", "-I", __file__, parser],
                             input=json.dumps([m["payload_hex"] for m in messages[:128]]),
                             timeout=20, capture_output=True, text=True, check=True)
        for msg, values in zip(messages, json.loads(run.stdout)):
            if values:
                msg["metadata"]["satellite_measurements"] = values
                msg["metadata"]["telemetry_parser"] = parser
                msg["message_type"] = "satellite_measurements"
    except (ValueError, OSError, subprocess.SubprocessError):
        logging.warning("Telemetry parser unavailable for %s", parser)


if __name__ == "__main__":
    from satellites import telemetry
    parser = getattr(telemetry, sys.argv[1])
    output = []
    for payload in json.load(sys.stdin):
        try:
            values = dict(list(measurements(parser.parse(bytes.fromhex(payload))))[:32])
        except Exception:
            values = {}
        output.append(values)
    print(json.dumps(output, allow_nan=False))
