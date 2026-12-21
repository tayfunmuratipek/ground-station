"""Handle bounded, complete products emitted by a satellite file decoder."""
import base64
import hashlib
import io
import re
import struct
import wave
import zlib

LIMIT = 4 * 1024**2
TYPES = {'png':'Image','jpg':'Image','wav':'Audio','mp4':'Video'}


def product_type(data):
    if not 16 <= len(data) <= LIMIT:
        return None
    if data.startswith(b'RIFF') and data[8:12]==b'WAVE' and int.from_bytes(data[4:8],'little')+8 == len(data):
        try:
            with wave.open(io.BytesIO(data)) as w:
                count = w.getnframes()
                if count and len(w.readframes(count)) == count*w.getsampwidth()*w.getnchannels():
                    return 'wav'
        except (ValueError,wave.Error,EOFError,struct.error):
            return None
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        i=8
        chunks=[]
        while i+12<=len(data):
            size=int.from_bytes(data[i:i+4],'big')
            end=i+8+size
            if end+4>len(data) or zlib.crc32(data[i+4:end])!=int.from_bytes(data[end:end+4],'big'):
                return None
            chunks.append(data[i+4:i+8])
            i=end+4
        if i==len(data) and chunks[:1]==[b'IHDR'] and b'IDAT' in chunks and chunks[-1:]==[b'IEND']:
            return 'png'
    if (data.startswith(b'\xff\xd8\xff') and data.endswith(b'\xff\xd9') and b'\xff\xda' in data
            and any(marker in data for marker in (b'\xff\xc0',b'\xff\xc2'))):
        return 'jpg'
    if data[4:8]==b'ftyp':
        pos=0
        boxes=set()
        while pos+8<=len(data):
            size=int.from_bytes(data[pos:pos+4],'big')
            if size<8 or pos+size>len(data):
                return None
            boxes.add(data[pos+4:pos+8])
            pos+=size
        if pos==len(data) and {b'mdat',b'moov'}<=boxes and b'vide' in data:
            return 'mp4'
    return None


def dark_weather_image(data):
    """Reject nearly black products while retaining small, visible strips."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > 32_000_000:
                return True
            im.thumbnail((1024, 1024))
            gray = im.convert('L')
            if 'A' in im.getbands() or 'transparency' in im.info:
                gray = Image.composite(gray, Image.new('L', im.size), im.convert('RGBA').getchannel('A'))
            hist = gray.histogram()
            # Ignore blank scan lines and a handful of isolated hot pixels.
            return sum(hist[19:]) * 100 < max(1, sum(hist[1:]))
    except (ValueError, OSError, Image.DecompressionBombError):
        return True


def native_scan(data, width=1568, strip=False):
    """Native MSU-MR scans contain 8-row strips, not georeferenced layers."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            if (im.mode not in ("L", "I;16", "I") or "transparency" in im.info
                    or im.width != width or im.height % 8 or im.width*im.height > 32_000_000
                    or (strip and im.height != 8)):
                return False
            # Exclude solid fills and isolated bright pixels on a blank canvas.
            hist = im.convert("L").histogram()
            return sum(hist[1:]) - max(hist[1:]) >= 8 and not dark_weather_image(data)
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def verified_weather(data, meta):
    count = meta.get("vcid5_blocks")
    if type(count) is not int or count < 1:
        return False
    strip = meta.get("lrpt_strip")
    product = meta.get("image_product")
    info = strip if strip is not None else product
    if not isinstance(info, dict) or type(info.get("channel")) is not int or not 1 <= info["channel"] <= 6:
        return False
    if strip is not None:
        w = strip.get("width")
        return (product is None and type(w) is int and 112 <= w <= 1568 and w % 8 == 0
                and native_scan(data, w, strip=True))
    return product.get("kind") in ("msu_mr", "infrared") and native_scan(data)


def collect(directory, start, *, weather=False):
    if not directory.is_dir() or directory.is_symlink():
        return []
    products=[]
    budget=LIMIT
    paths = directory.iterdir()
    if weather:
        from app.image_products import product, geolocation
        paths = sorted(p for p in paths if "channel" in product(p))
    for p in paths:
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(directory.resolve()):
            continue
        if weather and p.suffix.lower() not in (".png", ".jpg", ".jpeg", ".tif", ".tiff"):
            continue
        if weather and (p.stat().st_size > budget or p.suffix.lower() in (".tif", ".tiff")):
            if budget < 65536 or p.stat().st_size > 64*1024**2:
                continue
            from PIL import Image
            try:
                with Image.open(p) as source:
                    if source.width * source.height > 32_000_000:
                        continue
                    if source.mode not in ("L", "I;16", "I") or "transparency" in source.info:
                        continue
                    encoded = io.BytesIO()
                    source.convert("L").save(encoded, "JPEG", quality=86)
                    data = encoded.getvalue()
            except (OSError, ValueError, Image.DecompressionBombError):
                continue
        elif p.stat().st_size <= budget:
            data = p.read_bytes()
        else:
            continue
        if len(data) > budget:
            continue
        ext=product_type(data)
        if not ext:
            continue
        if weather and not native_scan(data):
            continue
        budget-=len(data)
        key=hashlib.sha256(data).hexdigest()
        products.append({'captured_at':start,'message_type':'satellite_media',
            'decode_status':'decoded','message_content':f'{TYPES[ext]} {key}',
            'metadata':{'satellite_media':base64.b64encode(data).decode('ascii')}})
        if weather:
            products[-1]["metadata"]["image_product"] = {**product(p), **geolocation(p)}
    return products


def attachment(data):
    ext=product_type(data)
    if not ext:
        raise ValueError('Unrecognized satellite product')
    return {'path':f'media/{hashlib.sha256(data).hexdigest()}.{ext}',
            'label':TYPES[ext],'size_bytes':len(data)}
