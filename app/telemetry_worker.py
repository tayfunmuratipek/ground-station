"""Parse frame bytes in an isolated interpreter with a fixed local decoder."""
import importlib
import json
from itertools import islice
from pathlib import Path
import sys
import re

sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from app.telemetry_fields import measurements, LIMIT


def parse(engine, name, frames):
    if not re.fullmatch('[a-zA-Z][a-zA-Z0-9_]*', name):
        raise ValueError('Invalid parser')
    if engine == 'gr':
        from satellites import telemetry
        decoder = getattr(telemetry,name).parse
    elif engine == 'kaitai':
        module=importlib.import_module('satnogsdecoders.decoder.'+name)
        from kaitaistruct import KaitaiStruct
        cls, = [v for v in vars(module).values() if isinstance(v,type)
                and v.__module__ == module.__name__ and issubclass(v,KaitaiStruct)]
        decoder=cls.from_bytes
    else:
        raise ValueError('Unknown engine')
    for frame in frames:
        try:
            obj=decoder(bytes.fromhex(frame))
            yield dict(islice(measurements(obj),LIMIT))
        except Exception:
            yield {}


if __name__ == '__main__':
    print(json.dumps(list(parse(*sys.argv[1:],json.load(sys.stdin))),allow_nan=False))
