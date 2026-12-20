"""Bounded spacecraft measurements. Never export arbitrary text or packet bytes."""
import enum
import math
import re
from itertools import islice

LIMIT = 512
FIELD = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,62}")
SCIENCE = re.compile(
    r"temp|volt|current|batt|power|uptime|rssi|solar|panel|cell|charge|ibus|vbus|vbat|ibat|"
    r"vboost|curin|curout|sun|magnet|gyro|accel|bdot|adcs|attitude|quaternion|torque|"
    r"radiat|radioactivity|dose|geiger|sensor|experiment|payload_data|pressure|humidity|light|flux|"
    r"gamma|spectromet|photon|ionospher|ion_density|plasma|irradiance|particle|neutron|proton|electron|angular_velocity|"
    r"altitude|latitude|longitude|velocity|gps|gnss|health|status|fault|error|reset|boot|"
    r"watchdog|safe_mode|subsystem|packets_|eps|thermal|valid|timestamp|"
    r"(?:^|[._])(?:lat|lon|lng|alt|speed|state|mode|obc|mppt|imu|rtc|adc|vcc|pa|rx|tx)(?:[._]|$)", re.I)
PRIVATE = re.compile(r"password|secret|token|key|address|station|observer|receiver_location|email|callsign|identity|serial_number|ground_", re.I)


def allowed(name, value):
    if (not isinstance(name,str) or len(name)>192 or not SCIENCE.search(name)
            or PRIVATE.search(name) or not FIELD.fullmatch(name.split('.')[0])
            or not all(FIELD.fullmatch(k) or re.fullmatch('[0-9]{1,3}',k) for k in name.split('.')[1:])):
        return False
    if type(value) not in (int,float,bool) or not -2**53 < value < 2**53 or not math.isfinite(value):
        return False
    leaf = name.lower().split('.')[-1]
    if leaf in ('latitude_deg','lat_deg') and abs(value)>90:
        return False
    if leaf in ('longitude_deg','lon_deg') and abs(value)>180:
        return False
    return True


def measurements(obj, prefix="", depth=0):
    if depth > 9:
        return
    if isinstance(obj, dict):
        items = obj.items()
    elif isinstance(obj,(list,tuple)):
        items = enumerate(obj)
    elif hasattr(obj,'_io') and hasattr(obj,'__dict__'):
        # Generated Kaitai fields and computed instances only.
        def fields():
            yield from vars(obj).items()
            for k, prop in vars(type(obj)).items():
                if isinstance(prop,property) and not k.startswith('_'):
                    try:
                        yield k,getattr(obj,k)
                    except (ArithmeticError,ValueError,AttributeError,IndexError,TypeError):
                        continue
        items = fields()
    else:
        return
    for key,value in islice(items,512):
        if isinstance(key,int) and isinstance(obj,(list,tuple)):
            key=str(key)
        elif not isinstance(key,str) or key.startswith('_'):
            continue
        else:
            key=re.sub(r'[^A-Za-z0-9_]+','_',key.strip()).strip('_')
            if not FIELD.fullmatch(key):
                continue
        if isinstance(obj,dict) and isinstance(obj.get('valid'),dict) and obj['valid'].get(key) is False:
            continue
        name=prefix+key
        if isinstance(value,enum.Enum):
            value=value.value
        if isinstance(value,str) and hasattr(value,'intvalue'):
            value=value.intvalue
        if allowed(name,value):
            yield name,value
        elif not isinstance(value,(bytes,bytearray,str)):
            yield from measurements(value,name+'.',depth+1)
