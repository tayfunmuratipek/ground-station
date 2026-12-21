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


def image_packet(data, context):
    # AO-123 transmits a 0x0322 envelope. Only adapt the RS-decoded
    # 223-byte CCSDS output. The CRC here belongs to the SSDV container,
    # not an independent over-the-air integrity check.
    if (context.get("norad_id") == 61781 and context.get("frequency_hz") == 436210000
            and context.get("protocol") == "SATYAML.CCSDS CONCATENATED"
            and len(data) == 223 and data.startswith(b"\x03\x22")):
        body = bytes.fromhex("66da4bf8ef00") + data[6:219]
        return packet(b"U" + body + zlib.crc32(body).to_bytes(4, "big") + bytes(32))
    return packet(data)


def assemble(messages, context, start, root=Path("/var/lib/ground-station/ssdv")):
    from app.ax25_telemetry import information
    import hashlib
    session=context.get("capture_session_key")
    groups={}
    if not session:
        return []
    for msg in messages:
        try:
            data=bytes.fromhex(msg.get("payload_hex") or "")
        except (ValueError,TypeError):
            continue
        if context["protocol"]=="AX25":
            info=information(data)
            if info and info[:2]==b"\x03\xf0":
                data=info[2:]
        p=image_packet(data, context)
        if not p:
            continue
        seq=int.from_bytes(p[7:9],"big")
        if seq>=8192:
            continue
        group=hashlib.sha256(str((session,context["norad_id"],context["frequency_hz"])).encode()
                             +p[1:7]+p[9:11]).hexdigest()
        folder=root/group
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        identity=hashlib.sha256(str(context["norad_id"]).encode()+p[1:7]+p[9:11]+bytes([p[11]&0xfb])).hexdigest()
        msg.setdefault("metadata", {})["ssdv_packet"] = dict(image_id=p[6],packet_id=seq)
        if not (folder/"done").exists():
            dest = folder/f"{seq}.pkt"
            if dest.exists() and dest.read_bytes()!=p:
                (folder/"conflict").touch()
                continue
            if not dest.exists():
                with tempfile.NamedTemporaryFile(dir=folder,delete=False) as tmp:
                    tmp.write(p)
                Path(tmp.name).replace(dest)
            (folder/identity).touch()
            groups[folder] = identity
    products=[]
    for folder in groups:
        parts={int(f.stem):f.read_bytes() for f in folder.glob("*.pkt")}
        if (folder/"conflict").exists():
            continue
        import json
        for other in root.glob("*/"+groups[folder]):
            peer = other.parent
            if (peer == folder or peer.is_symlink() or other.stat().st_mtime < time.time()-86400
                    or (peer/"conflict").exists()):
                continue
            prior = {int(f.stem):f.read_bytes() for f in peer.glob("*.pkt")}
            if compatible(parts, prior):
                parts.update(prior)
        progress = packet_progress(parts)
        (folder/"progress.json").write_text(json.dumps(progress))
        if not complete(parts):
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
            digest=hashlib.sha256(src.read_bytes()).hexdigest()
            if any((p.parent/"done").is_file() and (p.parent/"done").read_text()==digest
                   for p in root.glob("*/"+groups[folder])):
                continue
            for item in collect(out,start):
                item["metadata"].update(ssdv_complete=True,ssdv_packets=len(parts),ssdv_image_id=parts[0][6],ssdv_progress=progress)
                products.append(item)
                (folder/"done").write_text(digest)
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


def packet_progress(parts):
    ends = [i for i,p in parts.items() if p[11]&4]
    known = len(ends)==1 and ends[0]==max(parts)
    stop = max(parts, default=-1)+1
    return dict(received=len(parts), expected=stop if known else None,
                missing=[i for i in range(stop) if i not in parts],
                percent=round(100*len(parts)/stop, 2) if known else None)


def compatible(a,b):
    # Image IDs wrap. Require an identical shared packet and no conflicting IDs.
    overlap = a.keys() & b.keys()
    return bool(overlap) and all(a[k] == b[k] for k in overlap) and all(
        packet(p) == p and i == int.from_bytes(p[7:9],"big") for i,p in b.items())
