"""Bounded validation for approved METEOR image products."""

import io

METEOR_IMAGE_LIMIT = 8 * 1024**2
METEOR_TOTAL_LIMIT = 24 * 1024**2

APPROVED_PRODUCTS = {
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


def verified_composite(data, meta):
    from PIL import Image
    from app.live_media import dark_weather_image

    if not isinstance(meta, dict):
        return False

    count = meta.get("vcid5_blocks")

    if type(count) is not int or count < 1:
        return False

    if meta.get("lrpt_strip") is not None:
        return False

    spec = approved_spec(meta.get("image_product"))

    if spec is None:
        return False

    if not 16 <= len(data) <= METEOR_IMAGE_LIMIT:
        return False

    try:
        with Image.open(io.BytesIO(data)) as image:
            if (
                image.format != "PNG"
                or image.mode != spec["mode"]
                or image.width != spec["width"]
                or image.height < 8
                or image.width * image.height > 32_000_000
                or "transparency" in image.info
            ):
                return False

            if (
                spec["mode"] == "L"
                and image.height % 8
            ):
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


def collect_meteor(directory, start, *, vcid5_blocks):
    """Collect approved lossless products, retaining legacy recovery."""
    import base64
    import hashlib
    import logging
    import tempfile
    from pathlib import Path

    from app.live_media import collect
    from app.meteor_products import generate

    log = logging.getLogger(__name__)
    directory = Path(directory)

    if type(vcid5_blocks) is not int or vcid5_blocks < 1:
        return []

    if not directory.is_dir() or directory.is_symlink():
        return []

    products = []
    remaining = METEOR_TOTAL_LIMIT

    try:
        with tempfile.TemporaryDirectory(
            prefix="gs-meteor-products-"
        ) as temp:

            output = Path(temp)
            names, stats = generate(directory, output)

            for name in APPROVED_PRODUCTS:
                if name not in names:
                    continue

                path = output / name

                if (
                    not path.is_file()
                    or path.is_symlink()
                    or path.stat().st_size >
                    min(remaining, METEOR_IMAGE_LIMIT)
                ):
                    continue

                data = path.read_bytes()

                meta = {
                    "vcid5_blocks": vcid5_blocks,
                    "image_product": product_metadata(name),
                    "meteor_processing": stats,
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

                remaining -= len(data)

    except Exception as exc:
        log.warning(
            "Meteor composite unavailable; "
            "preserving native recovery: %s", exc
        )

    if products:
        log.info(
            "Meteor approved products=%d bytes=%d",
            len(products),
            METEOR_TOTAL_LIMIT - remaining,
        )
        return products

    return collect(directory, start, weather=True)
