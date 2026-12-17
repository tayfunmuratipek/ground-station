"""Assemble complete 256-byte SSDV images from verified packet payloads."""
import logging
import shutil
import subprocess
import tempfile
import time
import zlib
from pathlib import Path
from app.live_media import collect


def packet(data):
    if len(data)==255 and data[:1] in (b'f', b'g'):
        data = b'U'+data
    if len(data)!=256 or data[:2] not in (b'Uf', b'Ug') or not data[9] or not data[10]:
        return None
    end = 220 if data[1]==102 else 252
    if zlib.crc32(data[1:end]) != int.from_bytes(data[end:end+4],"big"):
        return None
    return data


def complete(parts):
    if not parts or 0 not in parts or max(parts)+1!=len(parts):
        return False
    return all(bool(p[11]&4)==(i==len(parts)-1) for i,p in parts.items())


def assemble(messages, context, start, root=Path("/var/lib/ground-station/ssdv")):
    from app.ax25_telemetry import information
    import hashlib
    session=context.get("capture_session_key")
    groups=set()
    if not session:
        return []
    for msg in messages:
        data=bytes.fromhex(msg.get("payload_hex") or "")
        if context["protocol"]=="AX25":
            info=information(data)
            if info and info[:2]==b"\x03\xf0":
                data=info[2:]
        p=packet(data)
        if not p:
            continue
        seq=int.from_bytes(p[7:9],"big")
        if seq>=8192:
            continue
        group=hashlib.sha256(str((session,context["norad_id"],context["frequency_hz"])).encode()
                             +p[1:7]+p[9:11]).hexdigest()
        folder=root/group
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        if not (folder/"done").exists():
            dest = folder/f"{seq}.pkt"
            if dest.exists() and dest.read_bytes()!=p:
                (folder/"conflict").touch()
                continue
            dest.write_bytes(p)
            groups.add(folder)
    products=[]
    for folder in groups:
        parts={int(f.stem):f.read_bytes() for f in folder.glob("*.pkt")}
        if (folder/"conflict").exists() or not complete(parts):
            continue
        with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
            src=Path(tmp)/"frame.bin"
            src.write_bytes(b"".join(parts[i] for i in range(len(parts))))
            out=Path(tmp)/"images"
            out.mkdir()
            image=out/"image.jpg"
            subprocess.run(["ssdv","-d",str(src),str(image)],capture_output=True,check=True,timeout=12)
            from PIL import Image
            with Image.open(image) as im:
                if im.size != (16*parts[0][9],16*parts[0][10]):
                    continue
                im.load()
            for item in collect(out,start):
                item["metadata"].update(ssdv_complete=True,ssdv_packets=len(parts))
                products.append(item)
                (folder/"done").touch()
    return products


def extend(messages,context,start):
    if not shutil.which("ssdv"):
        return
    root=Path("/var/lib/ground-station/ssdv")
    try:
        if root.exists():
            import re
            for old in root.iterdir():
                if re.fullmatch("[0-9a-f]{64}",old.name) and not old.is_symlink() and old.stat().st_mtime<time.time()-86400:
                    shutil.rmtree(old)
        messages.extend(assemble(messages,context,start,root))
    except (OSError,ValueError,subprocess.SubprocessError):
        logging.exception("SSDV assembly failed; keeping decoded frames")
