"""Handle bounded, complete products emitted by a satellite file decoder."""
import base64
import hashlib
import io
import re
import struct
import wave
import zlib

LIMIT = 4 * 1024**2
CW_AUDIO_LIMIT = 20 * 1024**2
CW_AUDIO_MAX_FRAMES = 8000 * 1200
TYPES = {'png':'Image','jpg':'Image','wav':'Audio','mp4':'Video'}


def product_type(
    data, *, meteor_composite=False, meteor_native=False, cw_audio=False
):
    limit = LIMIT

    if cw_audio:
        if meteor_composite or meteor_native:
            return None

        if not 44 <= len(data) <= CW_AUDIO_LIMIT:
            return None

        if (
            not data.startswith(b"RIFF")
            or data[8:12] != b"WAVE"
            or int.from_bytes(data[4:8], "little") + 8 != len(data)
        ):
            return None

        try:
            with wave.open(io.BytesIO(data), "rb") as wav:
                frames = wav.getnframes()

                if (
                    wav.getnchannels() != 1
                    or wav.getsampwidth() != 2
                    or wav.getframerate() != 8000
                    or wav.getcomptype() != "NONE"
                    or not 1 <= frames <= CW_AUDIO_MAX_FRAMES
                ):
                    return None

                if len(wav.readframes(frames)) != frames * 2:
                    return None

                return "wav"

        except (ValueError, wave.Error, EOFError, struct.error):
            return None

    if meteor_composite:
        from app.meteor_media import METEOR_IMAGE_LIMIT

        if not data.startswith(b'\x89PNG\r\n\x1a\n'):
            return None

        limit = METEOR_IMAGE_LIMIT

    if meteor_native:
        from app.meteor_media import METEOR_IMAGE_LIMIT

        if not data.startswith(
            (b'\x89PNG\r\n\x1a\n', b'\xff\xd8\xff')
        ):
            return None

        limit = METEOR_IMAGE_LIMIT

    if not 16 <= len(data) <= limit:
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
            if im.mode in ("I;16", "I"):
                scale = min(
                    1.0,
                    1024 / im.width,
                    1024 / im.height,
                )

                if scale < 1.0:
                    im = im.resize(
                        (
                            max(1, int(im.width * scale)),
                            max(1, int(im.height * scale)),
                        ),
                        Image.Resampling.LANCZOS,
                    )
            else:
                im.thumbnail((1024, 1024))

            gray = im.convert('L')
            if 'A' in im.getbands() or 'transparency' in im.info:
                gray = Image.composite(gray, Image.new('L', im.size), im.convert('RGBA').getchannel('A'))
            hist = gray.histogram()
            # Ignore blank scan lines and a handful of isolated hot pixels.
            return sum(hist[19:]) * 100 < max(1, sum(hist[1:]))
    except (ValueError, OSError, Image.DecompressionBombError):
        return True


def native_scan(
    data, width=1568, strip=False, optimized=False
):
    """Native MSU-MR scans contain 8-row strips, not georeferenced layers."""
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            if (im.mode not in ("L", "I;16", "I") or "transparency" in im.info
                    or im.width != width
                    or im.height < 8
                    or (not optimized and im.height % 8)
                    or im.width*im.height > 32_000_000
                    or (strip and im.height != 8)):
                return False
            # Exclude solid fills and isolated bright pixels on a blank canvas.
            if im.mode in ("I;16", "I"):
                import numpy as np

                pixels = np.asarray(im)

                if pixels.min() < 0 or pixels.max() > 65535:
                    return False

                hist = np.bincount(
                    pixels.ravel().astype(np.int32),
                    minlength=65536,
                )

                nonzero = hist[1:]
                variation = int(nonzero.sum() - nonzero.max())
            else:
                hist = im.convert("L").histogram()
                variation = sum(hist[1:]) - max(hist[1:])

            return variation >= 8 and not dark_weather_image(data)
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def verified_native_product(data, meta):
    """Validate native scans and their optimized representations."""
    from PIL import Image
    from app.meteor_media import METEOR_IMAGE_LIMIT

    if not isinstance(meta, dict):
        return False

    product = meta.get("image_product")

    if (
        not isinstance(product, dict)
        or product.get("kind") not in ("msu_mr", "infrared")
        or type(product.get("channel")) is not int
        or not 1 <= product["channel"] <= 6
        or meta.get("lrpt_strip") is not None
    ):
        return False

    if product_type(data, meteor_native=True) not in ("png", "jpg"):
        return False

    info = meta.get("image_optimization")

    if info is None:
        return native_scan(data)

    if not isinstance(info, dict):
        return False

    if info.get("algorithm") != "adaptive_png_v1":
        return False

    ow = info.get("original_width")
    oh = info.get("original_height")
    nw = info.get("width")
    nh = info.get("height")
    size = info.get("original_size_bytes")
    fmt = info.get("original_format")

    original_hash = info.get("original_sha256")
    optimized_hash = info.get("optimized_sha256")

    if (
        not isinstance(original_hash, str)
        or not re.fullmatch(r"[0-9a-f]{64}", original_hash)
        or optimized_hash != hashlib.sha256(data).hexdigest()
    ):
        return False

    if any(type(v) is not int for v in (ow, oh, nw, nh, size)):
        return False

    if (
        ow != 1568
        or oh < 8
        or oh % 8
        or ow * oh > 32_000_000
        or not 1 <= nw <= ow
        or not 8 <= nh <= oh
        or size < 16
        or fmt not in ("PNG", "JPEG", "TIFF")
        or abs(nw * oh - nh * ow) > max(ow, oh)
        or (fmt != "TIFF" and size <= METEOR_IMAGE_LIMIT)
    ):
        return False

    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.size != (nw, nh) or im.format != "PNG":
                return False
    except (OSError, ValueError, Image.DecompressionBombError):
        return False

    return native_scan(
        data,
        width=nw,
        optimized=True,
    )


def verified_weather(data, meta):
    from app.meteor_media import verified_composite

    if not isinstance(meta, dict):
        return False

    image = meta.get("image_product")

    if (
        isinstance(image, dict)
        and image.get("algorithm") == "meteor_composite_v1"
    ):
        return (
            product_type(data, meteor_composite=True) == "png"
            and verified_composite(data, meta)
        )

    count = meta.get("vcid5_blocks")
    if type(count) is not int or count < 1:
        return False
    strip = meta.get("lrpt_strip")
    product = meta.get("image_product")
    info = strip if strip is not None else product
    if not isinstance(info, dict) or type(info.get("channel")) is not int or not 1 <= info["channel"] <= 6:
        return False
    if strip is not None:
        if meta.get("image_optimization") is not None:
            return False

        w = strip.get("width")
        return (product is None and type(w) is int and 112 <= w <= 1568 and w % 8 == 0
                and native_scan(data, w, strip=True))
    return verified_native_product(data, meta)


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
        # Inspect the file before allocating its full contents.
        from PIL import Image
        from app.image_optimizer import MAX_PIXELS

        try:
            size = p.stat().st_size

            if size < 16:
                continue

            with p.open("rb") as source:
                header = source.read(16)

            audiovisual = (
                header.startswith(b"RIFF")
                and header[8:12] == b"WAVE"
            ) or header[4:8] == b"ftyp"

            if audiovisual:
                if weather or size > budget:
                    continue
            else:
                # Large valid images remain eligible for optimization.
                with Image.open(p) as image:
                    if image.width * image.height > MAX_PIXELS:
                        continue
                    if getattr(image, "n_frames", 1) != 1:
                        continue

        except (OSError, ValueError, Image.DecompressionBombError):
            continue

        optimization = None

        if weather:
            from PIL import Image
            from app.meteor_media import optimize_native_image

            try:
                data, optimization = optimize_native_image(
                    p.read_bytes()
                )
            except (
                OSError, ValueError, Image.DecompressionBombError
            ):
                continue
        else:
            from PIL import Image
            from app.image_optimizer import optimize_image

            try:
                data = p.read_bytes()
                ext = product_type(data)

                if ext not in ("wav", "mp4"):
                    data = optimize_image(data)

            except (OSError, ValueError, Image.DecompressionBombError):
                continue

        ext = product_type(data, meteor_native=weather)

        if not ext:
            continue

        if not weather and ext in ("wav", "mp4"):
            if len(data) > budget:
                continue
            budget -= len(data)

        # Non-weather images have independent byte budgets.
        # Their encoded bytes must satisfy product_type().
        key=hashlib.sha256(data).hexdigest()
        products.append({'captured_at':start,'message_type':'satellite_media',
            'decode_status':'decoded','message_content':f'{TYPES[ext]} {key}',
            'metadata':{'satellite_media':base64.b64encode(data).decode('ascii')}})
        if weather:
            products[-1]["metadata"]["image_product"] = {**product(p), **geolocation(p)}
            if optimization is not None:
                products[-1]["metadata"]["image_optimization"] = (
                    optimization
                )
    return products


def attachment(
    data, *, meteor_composite=False, meteor_native=False, cw_audio=False
):
    ext=product_type(
        data,
        meteor_composite=meteor_composite,
        meteor_native=meteor_native,
        cw_audio=cw_audio,
    )
    if not ext:
        raise ValueError('Unrecognized satellite product')
    return {'path':f'media/{hashlib.sha256(data).hexdigest()}.{ext}',
            'label':TYPES[ext],'size_bytes':len(data)}
