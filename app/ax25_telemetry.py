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
