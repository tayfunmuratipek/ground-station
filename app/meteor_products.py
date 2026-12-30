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
    "msu_mr_rgb_MCIR_corrected.png",
)

MERGED_PRODUCT = "MSU-MR-123-Merged.png"
INFRARED_PRODUCT = "MSU-MR-4-Infrared-Enhanced.png"


def merge_channels(directory, *, excluded_channels=()):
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

        if ch not in (1, 2, 3) or ch in excluded_channels:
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


def orbital_direction(directory):
    """Determine scan direction from embedded TLE and image timestamps."""
    from datetime import datetime, timezone
    import cbor2
    from skyfield.api import EarthSatellite, load, wgs84

    try:
        path = Path(directory) / "product.cbor"

        if path.is_symlink() or path.stat().st_size > 16 * 1024**2:
            return "unknown"

        data = cbor2.loads(path.read_bytes())
        tle = data["tle"]

        if data.get("instrument") != "msu_mr":
            return "unknown"

        norad = int(tle["norad"])

        if norad not in (57166, 59051):
            return "unknown"

        times = sorted({
            float(t)
            for item in data["images"]
            for t in item.get("timestamps", [])
            if type(t) in (int, float)
            and math.isfinite(t)
            and 946684800 < t < 4102444800
        })

        if len(times) < 2:
            return "unknown"

        duration = times[-1] - times[0]

        if not 5 <= duration <= 1200:
            return "unknown"

        ts = load.timescale(builtin=True)

        satellite = EarthSatellite(
            tle["line1"],
            tle["line2"],
            tle.get("name", "METEOR"),
            ts,
        )

        if satellite.model.satnum != norad:
            return "unknown"

        dates = [
            datetime.fromtimestamp(
                times[0] + duration * i / 8,
                timezone.utc,
            )
            for i in range(9)
        ]

        if abs(
            (satellite.epoch.utc_datetime() - dates[4])
            .total_seconds()
        ) > 14 * 86400:
            return "unknown"

        latitudes = []

        for date in dates:
            position = satellite.at(ts.from_datetime(date))

            if position.message is not None:
                return "unknown"

            latitude = float(
                wgs84.subpoint(position).latitude.degrees
            )

            if not math.isfinite(latitude):
                return "unknown"

            latitudes.append(latitude)

        changes = [
            b - a
            for a, b in zip(latitudes, latitudes[1:])
        ]

        if all(delta > 0 for delta in changes):
            return "ascending"

        if all(delta < 0 for delta in changes):
            return "descending"

        return "unknown"

    except (
        OSError, ValueError, KeyError, TypeError,
        ArithmeticError, RuntimeError,
    ):
        return "unknown"


def catalog_orbital_direction(norad_id, captured_at, orbit_csv):
    """Use the recorded pass time when SatDump omits a usable orbit."""
    from datetime import datetime, timedelta, timezone
    from skyfield.api import load, wgs84
    from app.iq_doppler_track import load_recording_orbit

    if norad_id not in (57166, 59051):
        return "unknown"
    try:
        start = datetime.fromisoformat(str(captured_at).replace("Z", "+00:00"))
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)
        ts = load.timescale(builtin=True)
        satellite, epoch = load_recording_orbit(
            orbit_csv, norad_id, start + timedelta(minutes=5), ts,
        )
        if abs((start - epoch).total_seconds()) > 14 * 86400:
            return "unknown"
        latitudes = []
        for minutes in (1, 3, 5):
            position = satellite.at(ts.from_datetime(start + timedelta(minutes=minutes)))
            if position.message is not None:
                return "unknown"
            latitudes.append(float(wgs84.subpoint(position).latitude.degrees))
        if all(a < b for a, b in zip(latitudes, latitudes[1:])):
            return "ascending"
        if all(a > b for a, b in zip(latitudes, latitudes[1:])):
            return "descending"
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, RuntimeError):
        pass
    return "unknown"


def generate(directory, output, *, rotate_180=None, fallback_direction="unknown"):
    """Generate only the approved publication products."""
    from PIL import Image
    from app.live_media import dark_weather_image
    import io

    directory = Path(directory)
    output = Path(output)

    output.mkdir(parents=True, exist_ok=True)

    def save(image, filename):
        # Apply the same pass orientation to every published product.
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

    from app.meteor_quality import assess_channel

    quality = {}

    for ch in range(1, 7):
        path = directory / f"MSU-MR-{ch}.png"

        if not path.is_file() or path.is_symlink():
            continue

        with Image.open(path) as image:
            quality[ch] = assess_channel(image)

    excluded = {
        ch for ch, result in quality.items()
        if result["status"] == "noise"
    }

    merged = None
    stats = {}

    try:
        merged, stats = merge_channels(
            directory,
            excluded_channels=excluded,
        )
    except ValueError as exc:
        if str(exc) != "No valid scan timestamps":
            raise

    stats["channel_quality"] = {
        str(ch): result
        for ch, result in quality.items()
    }
    stats["excluded_channels"] = sorted(excluded)

    direction = orbital_direction(directory)
    if direction == "unknown" and fallback_direction in ("ascending", "descending"):
        direction = fallback_direction

    if rotate_180 is None:
        rotate_180 = direction == "ascending"

    stats["orbital_direction"] = direction
    stats["rotation_degrees"] = 180 if rotate_180 else 0

    products = []

    if merged is not None and save(merged, MERGED_PRODUCT):
        products.append(MERGED_PRODUCT)

    for filename in RGB_PRODUCTS:
        required = (
            {1, 2, 3} if "3a21" in filename else {1, 2}
        )

        if filename == "msu_mr_rgb_MCIR_corrected.png":
            required = {4}
            if quality.get(4, {}).get("status") != "candidate":
                continue

        if required & excluded:
            continue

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

    if quality.get(4, {}).get("status") == "candidate":
        from app.meteor_infrared import enhance_infrared

        path = directory / "MSU-MR-4.png"

        try:
            with Image.open(path) as image:
                infrared, infrared_stats = enhance_infrared(image)

            if save(infrared, INFRARED_PRODUCT):
                products.append(INFRARED_PRODUCT)
                stats["infrared"] = infrared_stats

        except ValueError as exc:
            stats["infrared_rejection"] = str(exc)

    return products, stats
