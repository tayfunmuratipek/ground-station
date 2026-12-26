"""Receive-only profiles and conservative parsing of on-air evidence.

See docs/eqsl.md for mission references. A callsign is not a measurement.
"""
import re

# MIXED carrier descriptions are not a framing specification.
CARRIERS = {
    68792: {437175000: 'JS1YQU'},
    68798: {145850000: 'JJ2YXF', 436325000: 'JJ2YXG'},
    68797: {437200000: 'WS'},
    39444: {145935000: 'FC1FM'},
    7530: {29500000: None, 29502000: None, 145975000: None, 435100000: None},
    # No confirmed amateur CW identity. Historical catalog entries
    # disagree, so retain recordings for review only.
    68793: {436750000: None, 436830000: None},
}

# Only transcribe the literal V/A/D fields. D has no confirmed calibration.
FSI = re.compile(
    r'(?<![A-Z0-9.\-])([01]) *JS1YQU *FSISAT *([0-9]{1,2}) +'
    r'([0-9]\.[0-9]{2})V *(-?[0-9]\.[0-9]{2})A *(-?[0-9]{1,2}\.[0-9]{2})D(?![A-Z0-9.\-])'
)

WASEDA = re.compile(
    r'(?<![A-Z0-9])WS *([0-9]{4}) *([CD])([0-9]{4}) *([AB])'
    r' *S([0-9]{4}) *X([0-9]{4}) *Y([0-9]{4}) *Z([0-9]{4})(?![A-Z0-9])'
)
MAGNARO = re.compile(
    r'(?<![A-Z0-9])JJ2YX([FG]) +MAGNARO[ -]?([TP]) +'
    r'([A-F0-9]{16}) +([A-F0-9]{12})(?![A-Z0-9])'
)


def packets(norad, frequency, text):
    identity = CARRIERS.get(norad, {}).get(frequency)
    if not identity or not isinstance(text, str):
        return []
    found = []
    if norad == 68792:
        for m in FSI.finditer(text):
            fields = dict(prefix=m[1], mode_code=m[2], voltage_v=float(m[3]),
                          current_a=float(m[4]), raw_d=m[5])
            found.append(dict(text_start=m.start(), text_end=m.end(), fields=fields))
    elif norad == 68797:
        for m in WASEDA.finditer(text):
            raw = [int(m[i]) for i in (3, 5, 6, 7, 8)]
            if max(raw) > 4095:
                continue
            fields = dict(zip(
                ('battery_v', 'thermistor_v', 'strain_x_v', 'strain_y_v', 'strain_z_v'),
                (round(x * 5 / 4096, 4) for x in raw),
            ))
            fields.update(uptime_minutes=int(m[1]), charging=m[2] == 'C', kind=m[4])
            found.append(dict(text_start=m.start(), text_end=m.end(), fields=fields))
    elif norad == 68798:
        for m in MAGNARO.finditer(text):
            if identity != 'JJ2YX' + m[1] or m[2] != {'F': 'T', 'G': 'P'}[m[1]]:
                continue
            data = bytes.fromhex(m[3] + m[4])
            fields = dict(battery_current_ma=round(1136 - 9.09 * data[0], 2),
                          battery_v=round(data[1] * 4.096 * 4.6 / 256, 4))
            found.append(dict(text_start=m.start(), text_end=m.end(), fields=fields))
    return found


def cw_identity(norad, frequency, text):
    """Only strong literal evidence can be shown as an unverified candidate."""
    if not isinstance(text, str):
        return False
    if norad == 68792:
        return len(packets(norad, frequency, text)) >= 2
    if packets(norad, frequency, text):
        return True
    call = CARRIERS.get(norad, {}).get(frequency)
    if norad not in (68792, 68798) or not call:
        return False
    words = text.split()
    if words.count(call) < 2:
        return False
    return signature(norad, call, text)


def signature(norad, call, text):
    if norad == 68798:
        # A Morse hyphen may be transcribed as A. Keep the original text.
        part = 'T' if call == 'JJ2YXF' else 'P'
        return bool(re.search(r'\b' + call + r' +MAGNARO[ A]?' + part + r'\b', text))
    return False


def candidate(message, recovery):
    """Check integrity of the individual transcriptions before publication."""
    n = message.get("norad_id")
    f = message.get("frequency_hz")
    text = recovery.get("text")
    if n not in (68792, 68797, 68798) or not isinstance(f, (float, int)):
        return False
    if recovery.get("tracking_method") != "nominal_bursts":
        return cw_identity(n, f, text)
    bursts = recovery.get("bursts")
    if not isinstance(bursts, list) or not 1 <= len(bursts) <= 8:
        return False
    if f != recovery.get("frequency_hz"):
        return False
    previous = -16
    parts = []
    for burst in bursts:
        if not isinstance(burst, dict):
            return False
        start = burst.get("start_seconds")
        if type(start) is not int or start < previous + 16:
            return False
        previous = start
        if not isinstance(burst.get("text"), str):
            return False
        parts.append(burst["text"])
    if " ".join(parts) != text:
        return False
    if n == 68792:
        return sum(bool(packets(n, f, part)) for part in parts) >= 2
    if any(packets(n, f, part) for part in parts):
        return True
    call = CARRIERS.get(n, {}).get(f)
    if not call or n not in (68792, 68798):
        return False
    # Never join partial telemetry across different RF bursts.
    if sum(call in part.split() for part in parts) < 2:
        return False
    return any(signature(n, call, part)
               for part in parts if call in part.split())
