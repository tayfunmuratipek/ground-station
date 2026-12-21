"""Timestamp-aligned METEOR image composites."""

import math
from collections import Counter
from pathlib import Path

SCAN_INTERVAL = 1.231141
SCAN_HEIGHT = 8
TILE_WIDTH = 112
IMAGE_WIDTH = 1568
MAX_PIXELS = 32_000_000

RGB_PRODUCTS = (
    "msu_mr_rgb_AVHRR_3a21_False_Color_corrected.png",
    "msu_mr_rgb_AVHRR_221_False_Color_corrected.png",
)

MERGED_PRODUCT = "MSU-MR-123-Merged.png"


def merge_channels(directory):
    """Preserve reference tiles and fill gaps from other channels."""
    import cbor2
    from PIL import Image

    directory = Path(directory)
    metadata = directory / "product.cbor"

    if metadata.is_symlink() or metadata.stat().st_size > 16 * 1024**2:
        raise ValueError("Invalid product metadata")

    data = cbor2.loads(metadata.read_bytes())

    if data.get("instrument") != "msu_mr":
        raise ValueError("Unexpected instrument")

    channels = {}
    all_times = set()

    for item in data["images"]:
        ch = int(item["name"])

        if ch not in (1, 2, 3):
            continue

        if ch in channels:
            raise ValueError("Duplicate channel")

        filename = f"MSU-MR-{ch}.png"

        if item["file"] != filename:
            raise ValueError("Unexpected channel filename")

        path = directory / filename

        if path.is_symlink():
            raise ValueError("Unsafe channel path")

        times = item["timestamps"]

        with Image.open(path) as source:
            if (
                source.mode != "L"
                or source.width != IMAGE_WIDTH
                or source.height != len(times) * SCAN_HEIGHT
                or source.width * source.height > MAX_PIXELS
            ):
                raise ValueError("Invalid native channel")

            image = source.copy()

        mapping = {}

        for index, timestamp in enumerate(times):
            if type(timestamp) not in (int, float):
                continue

            if not math.isfinite(timestamp):
                continue

            if not 946684800 < timestamp < 4102444800:
                continue

            key = round(timestamp, 3)

            if key in mapping:
                raise ValueError("Duplicate scan timestamp")

            mapping[key] = index
            all_times.add(key)

        channels[ch] = (image, mapping)

    if not channels or not all_times:
        raise ValueError("No valid scan timestamps")

    origin = min(all_times)

    slots = {
        t: round((t - origin) / SCAN_INTERVAL)
        for t in all_times
    }

    if len(set(slots.values())) != len(slots):
        raise ValueError("Conflicting scan slots")

    for t, slot in slots.items():
        expected = origin + slot * SCAN_INTERVAL

        if abs(t - expected) >= 0.02:
            raise ValueError("Incompatible scan timing")

    height = (max(slots.values()) + 1) * SCAN_HEIGHT

    if height * IMAGE_WIDTH > MAX_PIXELS:
        raise ValueError("Composite exceeds pixel budget")

    merged = Image.new("L", (IMAGE_WIDTH, height))
    counts = Counter()

    for t in sorted(all_times):
        y = slots[t] * SCAN_HEIGHT

        for x in range(0, IMAGE_WIDTH, TILE_WIDTH):
            for ch in sorted(channels):
                image, mapping = channels[ch]

                if t not in mapping:
                    continue

                sy = mapping[t] * SCAN_HEIGHT

                tile = image.crop((
                    x, sy,
                    x + TILE_WIDTH,
                    sy + SCAN_HEIGHT,
                ))

                if tile.getbbox() is None:
                    continue

                merged.paste(tile, (x, y))
                counts[ch] += 1
                break

    if not counts:
        raise ValueError("Empty composite")

    stats = {
        "scan_positions": height // SCAN_HEIGHT,
        "valid_timestamps": len(all_times),
        "total_tiles": height // SCAN_HEIGHT * 14,
        "filled_tiles": sum(counts.values()),
        "channel_tiles": dict(counts),
    }

    return merged, stats


def generate(directory, output, *, rotate_180=False):
    """Generate only the approved publication products."""
    from PIL import Image
    from app.live_media import dark_weather_image
    import io

    directory = Path(directory)
    output = Path(output)

    output.mkdir(parents=True, exist_ok=True)

    def save(image, filename):
        if rotate_180:
            image = image.transpose(
                Image.Transpose.ROTATE_180
            )

        encoded = io.BytesIO()
        image.save(encoded, "PNG")
        blob = encoded.getvalue()

        if dark_weather_image(blob):
            return False

        (output / filename).write_bytes(blob)
        return True

    merged, stats = merge_channels(directory)
    products = []

    if save(merged, MERGED_PRODUCT):
        products.append(MERGED_PRODUCT)

    for filename in RGB_PRODUCTS:
        path = directory / filename

        if not path.is_file() or path.is_symlink():
            continue

        with Image.open(path) as image:
            if (
                image.mode != "RGB"
                or image.width != 2800
                or image.width * image.height > MAX_PIXELS
                or not image.getbbox()
            ):
                continue

            if save(image, filename):
                products.append(filename)

    return products, stats
