"""Extract only fixed-width, numeric APRS T# telemetry. Never publish free text."""
import re


def information(frame):
    for offset in range(0,70,7):
        addr = frame[offset:offset+7]
        if len(addr) != 7 or any(c & 1 for c in addr[:6]):
            return None
        call = bytes(c >> 1 for c in addr[:6])
        if not re.fullmatch(rb'[A-Z0-9]+ *', call):
            return None
        if addr[6] & 1:
            if not offset or len(frame) <= offset+7:
                return None
            return frame[offset+7:]
    return None


def numeric_telemetry(info):
    match = re.fullmatch(rb'\x03\xf0T#([0-9]{3})((?:,[0-9]{3}){5}),([01]{8})[^\r\n]*[\r\n]*',info)
    if not match:
        return None
    channels = [int(x) for x in match[2][1:].split(b',')]
    if max(channels)>255:
        return None
    return {'type':'aprs_telemetry','sequence':int(match[1]),'channels':channels,
            'digital':match[3].decode('ascii')}


def aprs_local(info):
    """Uncompressed APRS report. The sender may be a relayed ground station."""
    if not info.startswith(b"\x03\xf0") or not re.fullmatch(rb"[ -~]{1,256}",info[2:]):
        return {}
    body = info[2:].decode("ascii")
    local = {"aprs_text":body}
    m = re.match(r"(?:[!=]|[/@]\d{6}[zh/])(\d{2})([0-5]\d\.\d{2})([NS])."
                 r"(\d{3})([0-5]\d\.\d{2})([EW]).",body)
    if m:
        lat = (int(m[1])+float(m[2])/60)*(-1 if m[3]=="S" else 1)
        lon = (int(m[4])+float(m[5])/60)*(-1 if m[6]=="W" else 1)
        if abs(lat)<=90 and abs(lon)<=180:
            local["aprs_reported_position"] = [lat,lon]
    return local
