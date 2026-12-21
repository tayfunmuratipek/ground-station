"""Secondary AX.25 reception and bounded local SatYAML telemetry extraction."""
import json
import logging
from app.telemetry_fields import measurements
from app.instrument_fields import extract as extract_instruments
from app.science_priority import load_catalog
from app.cas9_telemetry import NORAD_ID as CAS9_NORAD_ID, parse as parse_cas9
from pathlib import Path
import re
import subprocess
import sys
import wave
import math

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
            (baud == 4800 and mode == "GMSK") or
            (baud == 9600 and mode in {"FSK", "GFSK", "GMSK", "MSK"})):
        return []
    if not Path("/usr/bin/atest").is_file():
        return []
    context["_fallback_engine"] = "direwolf"
    target = path.with_suffix(".wav")
    fm_audio(path, rate, target)
    # Dire Wolf defaults to V.27 8PSK at 4800. Request scrambled baseband.
    modem = ["-g"] if baud == 4800 else []
    run = subprocess.run(["/usr/bin/atest", "-F", "0", "-h", "-B", str(baud), *modem, str(target)],
                         capture_output=True, timeout=min(timeout, 30), check=True)
    return list(hex_frames(run.stdout.decode(errors="replace")))


def enrich(messages, parser, norad=None):
    frames=[m for m in messages if m.get('payload_hex')]
    if not frames:
        return
    worker=Path(__file__).with_name('telemetry_worker.py')
    engines=[]
    if parser and parser not in ('ax25','csp'):
        engines.append(('/usr/bin/python3','gr',parser))
    mapping=Path('/opt/ground-station-decoders/kaitai.json')
    if not mapping.is_file() or not (mapping.parent/"venv/bin/python").exists():
        mapping = mapping.parent/"generated/kaitai.json"
    if norad:
        name = None
        try:
            satellite = load_catalog().get(str(norad), {})
            name = satellite.get("kaitai_parser")
        except (OSError, ValueError, TypeError):
            logging.warning("Cannot read science parser catalog")

        if not name and mapping.is_file():
            try:
                name = json.loads(mapping.read_text()).get(str(norad))
            except (OSError, ValueError):
                logging.warning("Cannot read Kaitai mapping")

        interpreter = mapping.parent / "venv/bin/python"

        if name and interpreter.is_file():
            engines.append((str(interpreter), "kaitai", name))
    if norad == 39444 and parser == "funcube":
        for i in range(0, len(frames), 64):
            batch = frames[i:i+64]

            try:
                run = subprocess.run(
                    [
                        "/usr/bin/python3", "-I", str(worker),
                        "gr", "funcube_science"
                    ],
                    input=json.dumps(
                        [m["payload_hex"] for m in batch]
                    ),
                    timeout=20,
                    capture_output=True,
                    text=True,
                    check=True,
                )

                results = json.loads(run.stdout)

                if len(results) != len(batch):
                    raise ValueError("FUNcube result count mismatch")

                for msg, result in zip(batch, results):
                    if not result:
                        continue

                    meta = msg.setdefault("metadata", {})
                    meta["application_telemetry"] = result

            except (ValueError, OSError, subprocess.SubprocessError):
                logging.warning(
                    "FUNcube science parser unavailable"
                )
                break

    from app.erminaz_telemetry import (
        NORAD_IDS as ERMINAZ_NORAD_IDS,
        parse as parse_erminaz,
    )

    if norad in ERMINAZ_NORAD_IDS:
        for msg in frames:
            if msg.get("decode_status") != "decoded":
                continue

            meta = msg.setdefault("metadata", {})

            if (
                meta.get("verified") is False
                or meta.get("crc_valid") is False
                or meta.get("crc_ok") is False
            ):
                continue

            try:
                result = parse_erminaz(
                    bytes.fromhex(msg["payload_hex"])
                )
            except (ValueError, TypeError):
                continue

            if result:
                meta["application_telemetry"] = result

    from app.sakhacube_telemetry import (
        NORAD_ID as SAKHACUBE_NORAD_ID,
        parse as parse_sakhacube,
    )

    if norad == SAKHACUBE_NORAD_ID:
        for msg in frames:
            if msg.get("decode_status") != "decoded":
                continue

            meta = msg.setdefault("metadata", {})

            if any(
                meta.get(key) == False
                for key in ("verified", "crc_valid", "crc_ok")
            ):
                continue

            try:
                result = parse_sakhacube(
                    bytes.fromhex(msg.get("payload_hex") or "")
                )
            except (ValueError, TypeError):
                continue

            if result:
                meta["application_telemetry"] = result

    if norad == CAS9_NORAD_ID:
        for msg in frames:
            if msg.get("decode_status") != "decoded":
                continue

            meta = msg.setdefault("metadata", {})

            if any(
                meta.get(key) == False
                for key in ("verified", "crc_valid", "crc_ok")
            ):
                continue

            try:
                result = parse_cas9(
                    bytes.fromhex(msg.get("payload_hex") or "")
                )
            except (ValueError, TypeError):
                continue

            if result:
                meta["application_telemetry"] = result

    for exe,engine,name in engines:
        for i in range(0,len(frames),64):
            batch=frames[i:i+64]
            try:
                run=subprocess.run([exe,'-I',str(worker),engine,name],
                    input=json.dumps([m['payload_hex'] for m in batch]),
                    timeout=20,capture_output=True,text=True,check=True)
                if run.stderr.strip():
                    logging.debug(
                        "Telemetry parser diagnostics %s/%s: %s",
                        engine, name, run.stderr.strip()[:1000]
                    )
                for msg,values in zip(batch,json.loads(run.stdout),strict=True):
                    if values:
                        meta=msg.setdefault('metadata',{})
                        if msg.get("decode_status") == "decoded" and not any(
                                meta.get(k) == False for k in ("verified", "crc_ok", "crc_valid")):
                            instruments = extract_instruments(norad, engine, name, values)
                            if instruments:
                                meta.setdefault("instrument_fields", {})[engine+"."+name] = {
                                    item["name"]: values[item["name"]] for item in instruments
                                }
                        fields=meta.setdefault('satellite_measurements',{})
                        for k,v in values.items():
                            if len(fields)<512:
                                fields.setdefault(k,v)
                        meta.setdefault('telemetry_sources',[]).append(engine+'.'+name)
                        msg['message_type']='satellite_measurements'
            except (ValueError,OSError,subprocess.SubprocessError):
                logging.warning("Telemetry parser unavailable for %s/%s", engine,name)
                break
