"""Install generated parsers in a private environment, map exact unique names only."""
from collections import defaultdict
from pathlib import Path
import json,re,sys,sysconfig,importlib,inspect

import yaml
from kaitaistruct import KaitaiStruct

dest=Path(sysconfig.get_path("purelib"))/"satnogsdecoders"/"decoder"
(dest.parent/"__init__.py").touch()
(dest/"__init__.py").touch()
def normalized(s):
    return re.sub("[^a-z0-9]","",s.lower())

names=defaultdict(set)
for p in Path("/usr/lib/python3/dist-packages/satellites/satyaml").glob("*.yml"):
    data=yaml.safe_load(p.read_text())
    if data.get("norad") and data.get("name"):
        names[normalized(data["name"])].add(int(data["norad"]))
mapping=defaultdict(set)
for p in dest.glob("*.py"):
    name=normalized(p.stem)
    if len(name)<4 or len(names[name])!=1 or not re.fullmatch("[a-zA-Z][a-zA-Z0-9_]*",p.stem):
        continue
    try:
        mod=importlib.import_module("satnogsdecoders.decoder."+p.stem)
        cls,=[v for v in vars(mod).values() if inspect.isclass(v) and v.__module__==mod.__name__
              and issubclass(v,KaitaiStruct)]
    except Exception as exc:
        print("Skipping",p.name,exc)
        continue
    mapping[next(iter(names[name]))].add(p.stem)
result={str(k):next(iter(v)) for k,v in mapping.items() if len(v)==1}
if not result:
    raise SystemExit("No unique SatNOGS parser matches")
Path(sys.argv[1]).write_text(json.dumps(result,sort_keys=True))
print("Kaitai mappings:",len(result))
