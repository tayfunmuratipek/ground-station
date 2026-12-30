"""Bounded validation for approved METEOR image products."""

import hashlib
import io

METEOR_IMAGE_LIMIT = 8 * 1024**2

APPROVED_PRODUCTS = {
    "msu_mr_rgb_MCIR_corrected.png": {
        "kind": "false_color",
        "variant": "mcir_corrected",
        "mode": "RGB",
        "width": 2800,
    },
    "MSU-MR-123-Merged.png": {
        "kind": "msu_mr_merged",
        "variant": "123",
        "mode": "L",
        "width": 1568,
    },
    "msu_mr_rgb_AVHRR_3a21_False_Color_corrected.png": {
        "kind": "false_color",
        "variant": "3a21_corrected",
        "mode": "RGB",
        "width": 2800,
    },
    "msu_mr_rgb_AVHRR_221_False_Color_corrected.png": {
        "kind": "false_color",
        "variant": "221_corrected",
        "mode": "RGB",
        "width": 2800,
    },
}

APPROVED_PRODUCTS["MSU-MR-4-Infrared-Enhanced.png"] = {
    "kind": "infrared",
    "variant": "ch4_enhanced",
    "mode": "L",
    "width": 1568,
}


def product_metadata(filename):
    spec = APPROVED_PRODUCTS.get(filename)

    if spec is None:
        return None

    return {
        "kind": spec["kind"],
        "variant": spec["variant"],
        "algorithm": "meteor_composite_v1",
    }


def approved_spec(meta):
    if not isinstance(meta, dict):
        return None

    if meta.get("algorithm") != "meteor_composite_v1":
        return None

    for spec in APPROVED_PRODUCTS.values():
        if (
            meta.get("kind") == spec["kind"]
            and meta.get("variant") == spec["variant"]
        ):
            return spec

    return None


def verified_composite(
    data, meta, *, original=False, require_cadu=True
):
    from PIL import Image
    from app.live_media import dark_weather_image

    if not isinstance(meta, dict):
        return False

    count = meta.get("vcid5_blocks")

    if require_cadu and (type(count) is not int or count < 1):
        return False

    if meta.get("lrpt_strip") is not None:
        return False

    spec = approved_spec(meta.get("image_product"))

    if spec is None:
        return False

    if len(data) < 16:
        return False

    if not original and len(data) > METEOR_IMAGE_LIMIT:
        return False

    try:
        with Image.open(io.BytesIO(data)) as image:
            if (
                image.format != "PNG"
                or image.mode != spec["mode"]
                or image.height < 8
                or image.width * image.height > 32_000_000
                or "transparency" in image.info
            ):
                return False

            optimization = meta.get("image_optimization")

            if optimization is None:
                if image.width != spec["width"]:
                    return False

                if spec["mode"] == "L" and image.height % 8:
                    return False

            else:
                if original or not isinstance(optimization, dict):
                    return False

                if optimization.get("algorithm") != "adaptive_png_v1":
                    return False

                ow = optimization.get("original_width")
                oh = optimization.get("original_height")
                nw = optimization.get("width")
                nh = optimization.get("height")
                original_bytes = optimization.get("original_size_bytes")

                import hashlib
                import re

                original_hash = optimization.get("original_sha256")
                optimized_hash = optimization.get("optimized_sha256")

                if (
                    not isinstance(original_hash, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", original_hash)
                    or optimized_hash != hashlib.sha256(data).hexdigest()
                ):
                    return False

                if any(type(v) is not int for v in (
                    ow, oh, nw, nh, original_bytes
                )):
                    return False

                if (
                    ow != spec["width"]
                    or oh < 8
                    or ow * oh > 32_000_000
                    or original_bytes <= METEOR_IMAGE_LIMIT
                    or (nw, nh) != image.size
                    or not 1 <= nw <= ow
                    or not 8 <= nh <= oh
                    or abs(nw * oh - nh * ow) > max(ow, oh)
                ):
                    return False

                if spec["mode"] == "L" and oh % 8:
                    return False

            image.load()

            gray = image.convert("L")
            hist = gray.histogram()

            if sum(hist[1:]) - max(hist[1:]) < 8:
                return False

            if dark_weather_image(data):
                return False

            return True

    except (
        OSError,
        ValueError,
        Image.DecompressionBombError,
    ):
        return False


def optimize_native_image(data):
    """Preserve native scans unless encoding or resizing is required."""
    from PIL import Image
    from app.image_optimizer import optimize_image
    from app.live_media import native_scan

    if not native_scan(data):
        raise ValueError("Invalid native Meteor scan")

    from app.meteor_quality import assess_channel

    with Image.open(io.BytesIO(data)) as image:
        if assess_channel(image)["status"] == "noise":
            raise ValueError("Meteor channel sensor noise")

    original_size = len(data)

    with Image.open(io.BytesIO(data)) as source:
        ow, oh = source.size
        source_format = source.format
        source_mode = source.mode

    # Preserve supported native PNG and JPEG files.
    if (
        source_format in ("PNG", "JPEG")
        and original_size <= METEOR_IMAGE_LIMIT
    ):
        return data, None

    encoded = optimize_image(
        data,
        limit=METEOR_IMAGE_LIMIT,
    )

    with Image.open(io.BytesIO(encoded)) as result:
        result.load()
        nw, nh = result.size

        if result.mode != source_mode:
            raise ValueError("Native scan mode changed")

    if len(encoded) > METEOR_IMAGE_LIMIT:
        raise ValueError("Native image exceeds publication budget")

    return encoded, {
        "algorithm": "adaptive_png_v1",
        "original_width": ow,
        "original_height": oh,
        "width": nw,
        "height": nh,
        "original_size_bytes": original_size,
        "original_format": source_format,
        "original_sha256": hashlib.sha256(data).hexdigest(),
        "optimized_sha256": hashlib.sha256(encoded).hexdigest(),
    }


def collect_meteor(directory, start, *, vcid5_blocks, norad_id=None):
    """Collect approved lossless products, retaining legacy recovery."""
    import base64
    import hashlib
    import logging
    import tempfile
    from pathlib import Path

    from app.live_media import collect
    from app.meteor_products import generate, catalog_orbital_direction

    log = logging.getLogger(__name__)
    directory = Path(directory)

    if type(vcid5_blocks) is not int or vcid5_blocks < 1:
        return []

    if not directory.is_dir() or directory.is_symlink():
        return []

    products = []

    try:
        with tempfile.TemporaryDirectory(
            prefix="gs-meteor-products-"
        ) as temp:

            output = Path(temp)
            fallback_direction = "unknown"
            if norad_id in (57166, 59051):
                try:
                    import json
                    config = Path(__file__).resolve().parents[1] / "config" / "station.json"
                    satellites = Path(json.loads(config.read_text())["storage"]["satellites_dir"])
                    fallback_direction = catalog_orbital_direction(
                        norad_id, start, satellites / "meteor_search.csv"
                    )
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            if fallback_direction == "unknown":
                names, stats = generate(directory, output)
            else:
                names, stats = generate(
                    directory, output, fallback_direction=fallback_direction
                )

            for name in APPROVED_PRODUCTS:
                if name not in names:
                    continue

                path = output / name

                if (
                    not path.is_file()
                    or path.is_symlink()
                ):
                    continue

                data = path.read_bytes()

                meta = {
                    "vcid5_blocks": vcid5_blocks,
                    "image_product": product_metadata(name),
                    "meteor_processing": {
                        **stats,
                    },
                }

                if not verified_composite(data, meta, original=True):
                    continue

                if len(data) > METEOR_IMAGE_LIMIT:
                    from PIL import Image
                    from app.image_optimizer import optimize_image

                    original_size = len(data)

                    with Image.open(io.BytesIO(data)) as image:
                        ow, oh = image.size

                    original_hash = hashlib.sha256(data).hexdigest()

                    data = optimize_image(
                        data,
                        limit=METEOR_IMAGE_LIMIT,
                    )

                    with Image.open(io.BytesIO(data)) as image:
                        nw, nh = image.size

                    meta["image_optimization"] = {
                        "algorithm": "adaptive_png_v1",
                        "original_width": ow,
                        "original_height": oh,
                        "width": nw,
                        "height": nh,
                        "original_size_bytes": original_size,
                        "original_sha256": original_hash,
                        "optimized_sha256": hashlib.sha256(data).hexdigest(),
                    }

                if not verified_composite(data, meta):
                    continue

                digest = hashlib.sha256(data).hexdigest()

                meta["satellite_media"] = (
                    base64.b64encode(data).decode("ascii")
                )

                products.append({
                    "captured_at": start,
                    "message_type": "satellite_media",
                    "decode_status": "decoded",
                    "message_content": f"Image {digest}",
                    "metadata": meta,
                })


    except Exception as exc:
        log.warning(
            "Meteor composite unavailable; "
            "preserving native recovery: %s", exc
        )

    if products:
        log.info(
            "Meteor approved products=%d bytes=%d",
            len(products),
            sum(
                len(base64.b64decode(p["metadata"]["satellite_media"]))
                for p in products
            ),
        )
        return products

    return collect(directory, start, weather=True)
