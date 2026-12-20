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
    if engine == "gr" and name == "funcube_whole_orbit":
        from app.funcube_telemetry import WholeOrbitAssembler

        assembler = WholeOrbitAssembler()

        if not 1 <= len(frames) <= 256:
            yield {}
            return

        for frame in frames:
            if not assembler.add(bytes.fromhex(frame)):
                yield {}
                return

        yield assembler.result() or {}
        return

    if engine == "gr" and name == "funcube_science":
        from app.funcube_telemetry import parse as parse_funcube

        for frame in frames:
            try:
                yield parse_funcube(bytes.fromhex(frame)) or {}
            except Exception as exc:
                print(
                    f"FUNcube science parser: {type(exc).__name__}",
                    file=sys.stderr,
                )
                yield {}
        return

    if engine == 'gr':
        from satellites import telemetry
        if name == "funcube":
            module = importlib.import_module(
                "satellites.telemetry.funcube"
            )

            def decoder(payload):
                if len(payload) != 256:
                    raise ValueError(
                        "FUNcube frame must contain 256 bytes"
                    )
                return module.Frame.parse(payload)
        else:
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
        except Exception as exc:
            print(
                f"Telemetry parser {engine}.{name}: "
                f"{type(exc).__name__}",
                file=sys.stderr,
            )
            yield {}


if __name__ == '__main__':
    print(json.dumps(list(parse(*sys.argv[1:],json.load(sys.stdin))),allow_nan=False))
