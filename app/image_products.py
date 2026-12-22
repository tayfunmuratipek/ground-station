"""Preserve native SatDump products. Never align channels by their file sizes."""
import re
from pathlib import Path


def product(path):
    name = path.stem.lower()
    match = re.fullmatch(r"msu[-_]mr[-_]([1-6])", name)
    if match:
        channel = int(match[1])
        return {"channel": channel, "kind": "infrared" if channel >= 4 else "msu_mr"}
    for kind in ("natural_color", "false_color", "thermal", "infrared", "projected"):
        if kind in re.sub(r"[- ]+", "_", name):
            return {"kind": kind}
    return {"kind": "weather"}


def geolocation(path):
    """Read only explicitly geographically referenced WGS84 GeoTIFFs."""
    if path.suffix.lower() not in (".tif", ".tiff"):
        return {}
    from PIL import Image
    try:
        with Image.open(path) as image:
            tags = image.tag_v2
            keys = tags[34735]
            codes = {k: v for k, loc, n, v in zip(*[iter(keys[4:])]*4) if not loc and n == 1}
            if codes.get(1024) != 2 or codes.get(2048) != 4326 or codes.get(1025) != 1 or 34264 in tags:
                return {}
            dx, dy, _ = tags[33550]
            i, j, _, x, y, _ = tags[33922]
            west, north = x-i*dx, y+j*dy
            east, south = west+image.width*dx, north-image.height*dy
            if -180 <= west < east <= 180 and -90 <= south < north <= 90:
                return {"crs":"EPSG:4326", "bounds":[west,south,east,north]}
    except (ValueError, KeyError, TypeError, OSError, Image.DecompressionBombError):
        pass
    return {}


def credible_sstv(image):
    from PIL import ImageStat
    # Reject black frames and spatially uncorrelated snow, including coloured noise.
    from PIL import Image
    sample = image.convert("RGB")
    if max(sample.getextrema()[i][1] for i in range(3)) < 18:
        return False
    fine = ImageStat.Stat(sample)
    coarse = ImageStat.Stat(sample.resize((40,30), Image.Resampling.BOX))
    return max(fine.stddev) < 3 or max(coarse.stddev) > .27 * max(fine.stddev)


def active_sstv(task, path=Path("/etc/ground-station/sstv-events.json")):
    import json
    from datetime import datetime
    try:
        if not path.is_file():
            return False
        events = json.loads(path.read_text())
        for event in events:
            if (int(task["norad_id"]) == int(event["norad_id"])
                    and abs(float(task["center_frequency_hz"])-float(event["frequency_hz"])) <= 5000
                    and datetime.fromisoformat(event["start"]) < datetime.fromisoformat(task["set_at"])
                    and datetime.fromisoformat(task["rise_at"]) < datetime.fromisoformat(event["end"])
                    and datetime.fromisoformat(event["start"]) < datetime.fromisoformat(event["end"])):
                return True
    except (OSError, KeyError, ValueError, TypeError):
        return False
    return False
