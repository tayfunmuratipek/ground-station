"""Pi-only offline dependency checks. No station database or SDR access."""
import json
from pathlib import Path
import tempfile
import subprocess
import numpy as np
from PIL import Image
from app import ssdv
from app.lora_scan import gr_packets
from app.extra_radio import multimon
from tests.test_extra_radio import test_audio_on_pi
import wave

def verify():
    test_audio_on_pi()
    print("FM, USB, LSB OK")
    root=Path("/opt/ground-station-decoders")
    if not (root/"kaitai.json").is_file() or not (root/"venv/bin/python").exists():
        root=root/"generated"
    mapping=json.loads((root/"kaitai.json").read_text())
    if not mapping:
        raise RuntimeError("Empty Kaitai map")
    for name in sorted(set(mapping.values()))[:5]:
        subprocess.run([str(root/"venv/bin/python"),"-I","app/telemetry_worker.py","kaitai",name],
                       input=b"[]", check=True, stdout=subprocess.PIPE,timeout=10)
    print("Kaitai",len(mapping),"NORAD")
    with tempfile.TemporaryDirectory() as tmp:
        tmp=Path(tmp)
        p=tmp/"input.jpg"
        Image.new("RGB",(128,128),"red").save(p,quality=85,progressive=False)
        buf=tmp/"packets.bin"
        subprocess.run(["ssdv","-e","-c","TEST","-i","1",str(p),str(buf)],check=True,timeout=15)
        raw=buf.read_bytes()
        messages=[{"payload_hex":raw[i:i+256].hex()} for i in range(0,len(raw),256)]
        ctx=dict(norad_id=7,capture_session_key="simulation",frequency_hz=437000000,protocol="LORA")
        assert len(ssdv.assemble(messages,ctx,"2026-01-01T00:00:00Z",tmp/"cache"))==1
        print("SSDV JPEG OK")
        with wave.open(str(tmp/"silence.wav"),"wb") as w:
            w.setparams((1,2,48000,0,"NONE","NONE"))
            w.writeframes(bytes(96000))
        for baud in (1200,2400):
            assert not multimon(tmp/"silence.wav",baud)
        print("multimon-ng OK")
        np.zeros(250000,dtype="<c8").tofile(tmp/"test.fc32")
        subprocess.run(["/usr/bin/python3","-I","app/gr_lora_worker.py",str(tmp/"test.fc32"),
                        str(tmp/"out.json"),"436100000","7"],check=True,timeout=20)
        assert not json.loads((tmp/"out.json").read_text())
        print("gr-lora_sdr worker OK")

if __name__=="__main__":
    verify()
