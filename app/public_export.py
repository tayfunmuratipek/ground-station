"""Build a reviewable GitHub Pages snapshot from explicitly selected SQLite messages."""

import argparse
import base64
from app.live_media import attachment, verified_weather
from app.telemetry_fields import allowed, LIMIT
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import math
import re
from pathlib import Path
import sqlite3
import tempfile


FORMATS = {
    ".png": ("image", "image/png"),
    ".jpg": ("image", "image/jpeg"),
    ".jpeg": ("image", "image/jpeg"),
    ".webp": ("image", "image/webp"),
    ".gif": ("image", "image/gif"),
    ".wav": ("audio", "audio/wav"),
    ".mp3": ("audio", "audio/mpeg"),
    ".ogg": ("audio", "audio/ogg"),
    ".flac": ("audio", "audio/flac"),
    ".m4a": ("audio", "audio/mp4"),
    ".mp4": ("video", "video/mp4"),
    ".webm": ("video", "video/webm"),
    ".txt": ("file", "text/plain"),
    ".csv": ("file", "text/csv"),
    ".json": ("file", "application/json"),
    ".tif": ("file", "image/tiff"),
    ".tiff": ("file", "image/tiff"),
    ".bin": ("file", "application/octet-stream"),
}


def read_messages(database_path, message_ids, include_payload):
    fields = """
        id, satellite_name, norad_id, captured_at, frequency_hz,
        modulation, protocol, decoder, decoder_version, metadata
    """
    if include_payload:
        fields += ", message_content, payload_hex"
    rows = []
    database_uri = Path(database_path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(database_uri, uri=True)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("BEGIN")
        for start in range(0, len(message_ids), 500):
            batch = message_ids[start:start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows.extend(connection.execute(f"""
                SELECT {fields} FROM messages
                WHERE decode_status = 'decoded' AND id IN ({placeholders})
            """, batch))

    missing = set(message_ids) - {row["id"] for row in rows}
    if missing:
        raise ValueError(f"Missing or undecoded message IDs: {sorted(missing)}")
    return rows


def public_orbcomm_telemetry(row):
    """Allowlist measured satellite fields for unattended publication."""
    if row["protocol"] != "ORBCOMM" or row["decoder"] != "orbcomm":
        return None
    try:
        metadata = json.loads(row["metadata"] or "{}")
        fields = metadata["orbcomm_ephemeris"]
        satellite_id = fields["satellite_id"]
        if not isinstance(satellite_id, str) or not re.fullmatch(r"0x[0-9A-F]{2}", satellite_id):
            return None
        bounds = {
            "latitude_deg": (-90, 90), "longitude_deg": (-180, 180),
            "altitude_km": (300, 1200), "speed_km_s": (5, 9),
        }
        result = {"type": "orbcomm_ephemeris", "satellite_id": satellite_id}
        for name, (minimum, maximum) in bounds.items():
            value = fields[name]
            if type(value) not in (int, float) or not minimum <= value <= maximum:
                return None
            result[name] = value
        return result
    except (TypeError, ValueError, KeyError):
        return None


ORBCOMM_RF_IDENTITIES = {
    "0x1C": (41183, "ORBCOMM FM118", (137287500, 137737500)),
    "0x26": (41187, "ORBCOMM FM108", (137460000, 137712500)),
    "0x28": (41182, "ORBCOMM FM110", (137287500, 137737500)),
    "0x2A": (41184, "ORBCOMM FM112", (137662500, 137800000)),
    "0x2B": (41185, "ORBCOMM FM113", (137662500, 137800000)),
    "0x2E": (41189, "ORBCOMM FM116", (137662500, 137800000)),
    "0x2F": (41188, "ORBCOMM FM117", (137460000, 137712500)),
}


def matched_orbcomm_identity(satellite_id, norad_id, frequency_hz):
    """Identify a spacecraft only when packet ID, target, and channel agree."""
    identity = ORBCOMM_RF_IDENTITIES.get(satellite_id)
    if identity and norad_id == identity[0] and frequency_hz in identity[2]:
        return {"name": identity[1], "norad_id": identity[0]}
    return None


def public_telemetry(row):
    decoder, protocol = row["decoder"], row["protocol"]
    try:
        meta = json.loads(row["metadata"] or "{}")
    except (ValueError, TypeError):
        return None
    if not isinstance(meta, dict):
        return None
    if decoder in ("lora","direwolf","gr-satellites") and meta.get("ssdv_complete") is True:
        try:
            item = attachment(base64.b64decode(meta["satellite_media"],validate=True))
            if item["label"]=="Image" and item["path"].endswith(".jpg"):
                return {"type":"satellite_media","file":item}
        except (ValueError,KeyError,TypeError):
            return None
    if (decoder, protocol) == ("lora", "LORA"):
        sf, size = meta.get("sf"), meta.get("length")
        if (meta.get("crc_valid") is True and meta.get("bandwidth_hz") == 125000
                and type(sf) is int and 7 <= sf <= 12 and type(size) is int and 1 <= size <= 255):
            values = meta.get("satellite_measurements")
            if isinstance(values,dict):
                fields = {k:v for k,v in values.items() if allowed(k,v)}
                if 0 < len(fields) <= LIMIT:
                    return {"type":"satellite_measurements",**fields}
            return {"type":"lora_frame", "sf":sf, "length":size, "bandwidth_hz":125000}
        return None
    if decoder in ("gr-satellites","direwolf","lora") and isinstance(meta.get("satellite_measurements"), dict):
        values = {k:v for k,v in meta["satellite_measurements"].items() if allowed(k,v)}
        if 0 < len(values) <= LIMIT:
            return {"type":"satellite_measurements", **values}
    if (decoder == "gr-satellites" or (decoder, protocol) in
            {("satdump","LRPT"), ("sstv","SSTV")}):
        try:
            blob = json.loads(row["metadata"])["satellite_media"]
            data = base64.b64decode(blob,validate=True)
            meteor_composite = False
            meteor_native = False
            norad_id = dict(row).get("norad_id")

            if decoder == "satdump":
                if not verified_weather(data, meta):
                    return None

                image = meta.get("image_product")

                meteor_composite = (
                    isinstance(image, dict)
                    and image.get("algorithm") == "meteor_composite_v1"
                )

                if meteor_composite and norad_id not in (57166, 59051):
                    return None

                meteor_native = (
                    norad_id in (57166, 59051)
                    and isinstance(image, dict)
                    and image.get("kind") in ("msu_mr", "infrared")
                    and not meteor_composite
                )

            item = attachment(
                data,
                meteor_composite=meteor_composite,
                meteor_native=meteor_native,
            )
            if decoder != "gr-satellites" and item["label"] != "Image":
                return None
            return {"type":"satellite_media","file":item}
        except (ValueError,KeyError,TypeError):
            pass
    if row["protocol"] != "AX25" or row["decoder"] not in ("gr-satellites","direwolf","multimon-ng"):
        return public_orbcomm_telemetry(row)
    try:
        fields = json.loads(row["metadata"])["aprs_telemetry"]
        seq, channels, digital = fields["sequence"], fields["channels"], fields["digital"]
        if (type(seq) is int and 0 <= seq <= 999 and isinstance(channels, list)
                and len(channels) == 5 and all(type(x) is int and 0 <= x <= 255 for x in channels)
                and isinstance(digital, str) and re.fullmatch("[01]{8}", digital)):
            return {"type":"aprs_telemetry","sequence":seq,"channels":channels,"digital":digital}
    except (ValueError, KeyError, TypeError):
        pass
    return None


def public_message(row, include_payload):
    timestamp = datetime.fromisoformat(row["captured_at"])
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    frequency = row["frequency_hz"]
    message = {
        "id": f"msg-{row['id']}",
        "received_at": timestamp.astimezone(timezone.utc).isoformat(timespec="microseconds"),
        "satellite": {"name": row["satellite_name"], "norad_id": row["norad_id"]},
        "frequency_hz": frequency if frequency and math.isfinite(frequency) else None,
        "modulation": row["modulation"],
        "protocol": row["protocol"],
        "decoder_name": row["decoder"],
        "decoder_version": row["decoder_version"],
    }
    telemetry = public_telemetry(row)
    if telemetry and telemetry["type"] == "satellite_media":
        item = telemetry["file"]
        message["telemetry"] = {"type":"satellite_media"}
        message["media"] = [item]
        message["decoded_message"] = f"{item['label']} received from satellite ({item['size_bytes']} bytes)."
        if row["decoder"] == "satdump" and row["protocol"] == "LRPT":
            image = json.loads(row["metadata"]).get("image_product")

            from app.meteor_media import approved_spec

            if approved_spec(image) is not None:
                message["image_product"] = {
                    key: image[key]
                    for key in ("kind", "variant", "algorithm")
                }

                optimization = json.loads(row["metadata"]).get(
                    "image_optimization"
                )

                if optimization is not None:
                    message["image_optimization"] = {
                        key: optimization[key]
                        for key in (
                            "algorithm",
                            "original_width",
                            "original_height",
                            "width",
                            "height",
                            "original_size_bytes",
                            "original_sha256",
                            "optimized_sha256",
                        )
                    }

                descriptions = {
                    "123": "MSU-MR channels 1+2+3 merged",
                    "3a21_corrected": "AVHRR 3a21 false color corrected",
                    "221_corrected": "AVHRR 221 false color corrected",
                    "mcir_corrected": "MCIR · Infrared clouds over physical map",
                    "ch4_enhanced": "MSU-MR channel 4 · 3.9 µm infrared (uncalibrated)",
                }

                description = descriptions[image["variant"]]
                message["decoded_message"] = f"METEOR · {description} · LRPT"

            elif isinstance(image,dict) and image.get("kind") in ("natural_color","false_color","thermal","infrared","projected","msu_mr","weather"):
                if (
                    row["norad_id"] in (57166, 59051)
                    and image.get("kind") in ("msu_mr", "infrared")
                ):
                    message["image_product"] = {
                        "kind": image["kind"],
                        "channel": image["channel"],
                    }

                    optimization = json.loads(row["metadata"]).get(
                        "image_optimization"
                    )

                    if optimization is not None:
                        message["image_optimization"] = {
                            key: optimization[key]
                            for key in (
                                "algorithm",
                                "original_width",
                                "original_height",
                                "width",
                                "height",
                                "original_size_bytes",
                                "original_format",
                                "original_sha256",
                                "optimized_sha256",
                            )
                        }

                description=image["kind"].replace("_"," ").upper()
                if image.get("channel") in range(1,7):
                    description += f" channel {image['channel']}"
                message["decoded_message"] = f"METEOR · {description} · LRPT"
                bounds=image.get("bounds")
                if (image.get("crs")=="EPSG:4326" and isinstance(bounds,list) and len(bounds)==4
                        and all(type(v) in (float,int) for v in bounds)
                        and -180<=bounds[0]<bounds[2]<=180 and -90<=bounds[1]<bounds[3]<=90):
                    message["image_bounds_wgs84"]=bounds
            strip = json.loads(row["metadata"]).get("lrpt_strip")
            if isinstance(strip, dict):
                ch, width = strip.get("channel"), strip.get("width")
                if (type(ch) is int and 1 <= ch <= 6 and type(width) is int
                        and 0 < width <= 1568 and width % 8 == 0):
                    message["decoded_message"] = (
                        f"MSU-MR channel {ch} · {width} × 8 pixels · Partial LRPT image recovered from this pass."
                    )
    elif telemetry and telemetry["type"] == "lora_frame":
        message.update(telemetry=telemetry, packet_length_bytes=telemetry["length"],
                       crc_valid=True, rf={"bandwidth_hz":telemetry["bandwidth_hz"]})
        message["decoded_message"] = (
            f"LoRa SF{telemetry['sf']} · 125 kHz · {telemetry['length']} bytes · CRC verified."
        )
    elif telemetry and telemetry["type"] == "satellite_measurements":
        message["telemetry"] = telemetry
        message["decoded_message"] = " · ".join(
            f"{k.replace('_', ' ')} {v:g}" for k,v in list(telemetry.items())[1:5])
        if len(telemetry)>5:
            message["decoded_message"] += f" · {len(telemetry)-5} more fields"
    elif telemetry and telemetry["type"] == "aprs_telemetry":
        message["telemetry"] = telemetry
        message["decoded_message"] = (
            f"APRS telemetry #{telemetry['sequence']}. Analog channels 1–5 (raw counts): "
            + ", ".join(map(str, telemetry["channels"])) + f". Digital bits: {telemetry['digital']}."
        )
    elif telemetry:
        message["satellite"] = {"name": f"ORBCOMM (RF ID {telemetry['satellite_id']})", "norad_id": None}
        identity = matched_orbcomm_identity(
            telemetry["satellite_id"], row["norad_id"], row["frequency_hz"]
        )
        if identity:
            message["satellite"].update(identity)
        message["satellite"].update({
            "type": "Communications satellite", "operator": "ORBCOMM", "orbit_type": "LEO",
        })
        message["station_name"] = "Canary Islands Ground Station"
        message["rf"] = {"symbol_rate_baud": 4800}
        message["telemetry"] = telemetry
        message["satellite_position"] = {
            "latitude": telemetry["latitude_deg"], "longitude": telemetry["longitude_deg"],
            "altitude_km": telemetry["altitude_km"], "source": "Satellite-reported ephemeris",
        }
        message["decoded_message"] = (
            f"Satellite-reported position: {telemetry['latitude_deg']:.5f}°, "
            f"{telemetry['longitude_deg']:.5f}°. Altitude: {telemetry['altitude_km']:.1f} km. "
            f"Earth-fixed speed: {telemetry['speed_km_s']:.3f} km/s."
        )
    if include_payload:
        if row["message_content"] and not telemetry:
            message["decoded_message"] = row["message_content"]
        if row["payload_hex"]:
            message["payload_hex"] = row["payload_hex"]
    return message


def stage_attachment(item, manifest_dir, stage):
    relative = Path(item["path"])
    source = (manifest_dir / relative).resolve()
    if relative.is_absolute() or not source.is_relative_to(manifest_dir):
        raise ValueError("Attachment must be inside the media manifest directory")
    extension = source.suffix.lower()
    if extension not in FORMATS or not source.is_file():
        raise ValueError(f"Missing or unsupported media file: {relative}")
    kind, mime = FORMATS[extension]
    label = item.get("label") or {
        "image": "Image", "audio": "Audio", "video": "Video", "file": "Attachment",
    }[kind]
    if not isinstance(label, str):
        raise ValueError("Attachment label must be text")

    media_dir = stage / "media"
    media_dir.mkdir(exist_ok=True)
    temporary = media_dir / ".attachment.tmp"
    digest = hashlib.sha256()
    size = 0
    with source.open("rb") as input_file, temporary.open("wb") as output_file:
        for chunk in iter(lambda: input_file.read(1024 * 1024), b""):
            output_file.write(chunk)
            digest.update(chunk)
            size += len(chunk)
    if not size:
        raise ValueError(f"Empty media file: {relative}")
    filename = digest.hexdigest() + extension
    temporary.replace(media_dir / filename)
    attachment = {
        "kind": kind, "mime_type": mime, "path": f"media/{filename}",
        "label": label, "size_bytes": size,
    }
    preview = item.get("preview_png")
    if extension in {".tif", ".tiff"} and not preview:
        raise ValueError(f"TIFF attachment requires a preview_png: {relative}")
    if preview is not None:
        if extension not in {".tif", ".tiff"} or Path(preview).suffix.lower() != ".png":
            raise ValueError("preview_png requires a TIFF attachment and a PNG preview")
        staged = stage_attachment({"path": preview}, manifest_dir, stage)
        with (stage / staged["path"]).open("rb") as png:
            if png.read(8) != b"\x89PNG\r\n\x1a\n":
                raise ValueError("TIFF preview does not have a PNG header")
        attachment["preview"] = {"path": staged["path"], "size_bytes": staged["size_bytes"]}
    return attachment


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n",
                    encoding="utf-8")


ARCHIVE_PAGE_SIZE = 50


def write_message_archive(archive, messages):
    """Write content-versioned pages, ordered by receipt ID within each UTC day."""
    archive.mkdir(parents=True, exist_ok=True)
    days = defaultdict(list)
    for message in messages:
        days[message["received_at"][:10]].append(message)

    pages = []
    locations = {}
    for day, entries in sorted(days.items(), reverse=True):
        day_path = archive / day
        day_path.mkdir(exist_ok=True)
        entries.sort(key=lambda message: int(message["id"].rsplit("-", 1)[1]))
        day_pages = []
        for offset in range(0, len(entries), ARCHIVE_PAGE_SIZE):
            batch = entries[offset:offset + ARCHIVE_PAGE_SIZE]
            payload = json.dumps({
                "schema_version": 1, "date": day, "messages": list(reversed(batch)),
            }, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
            version = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            filename = f"page-{offset // ARCHIVE_PAGE_SIZE + 1:03d}-{version}.json"
            (day_path / filename).write_text(payload, encoding="utf-8")
            path = f"{day}/{filename}"
            day_pages.append({"path": path, "count": len(batch)})
            locations.update((message["id"], path) for message in batch)
        pages.extend(reversed(day_pages))
    write_json(archive / "index.json", {"schema_version": 2, "pages": pages})
    return locations


def export_public_snapshot(
    database_path, output_dir, message_ids, *, media_manifest=None,
    include_payload=False, latest_limit=50,
):
    message_ids = tuple(dict.fromkeys(message_ids))
    if not message_ids or any(type(value) is not int or value <= 0 for value in message_ids):
        raise ValueError("Select one or more positive message IDs")
    if type(latest_limit) is not int or latest_limit <= 0:
        raise ValueError("Latest message limit must be a positive integer")

    output_dir = Path(output_dir)
    if output_dir.exists() or output_dir.is_symlink():
        raise FileExistsError(output_dir)

    attachments = {}
    manifest_dir = None
    if media_manifest is not None:
        manifest = Path(media_manifest).resolve()
        manifest_dir = manifest.parent
        with manifest.open(encoding="utf-8") as file:
            attachments = json.load(file)
        if not isinstance(attachments, dict) or set(attachments) - set(map(str, message_ids)):
            raise ValueError("Media manifest may reference only selected message IDs")
        if any(not isinstance(items, list) for items in attachments.values()):
            raise ValueError("Media manifest entries must be arrays")

    rows = read_messages(database_path, message_ids, include_payload)
    with tempfile.TemporaryDirectory(prefix=".public-export-", dir=output_dir.parent) as temp:
        stage = Path(temp) / "snapshot"
        archive = stage / "messages"
        archive.mkdir(parents=True)
        messages = []
        for row in rows:
            message = public_message(row, include_payload)
            items = attachments.get(str(row["id"]), [])
            if items:
                message["media"] = [
                    stage_attachment(item, manifest_dir, stage) for item in items
                ]
            messages.append(message)

        messages.sort(key=lambda message: (message["received_at"], message["id"]), reverse=True)
        locations = write_message_archive(archive, messages)
        write_json(stage / "latest.json", {
            "schema_version": 1,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "total_messages": len(messages),
            "receptions": [],
            "messages": [
                {**message, "archive_page": locations[message["id"]]}
                for message in messages[:latest_limit]
            ],
        })
        stage.rename(output_dir)
    return len(messages)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="New staging directory")
    parser.add_argument("--message-id", type=int, action="append", required=True)
    parser.add_argument("--media-manifest", type=Path)
    parser.add_argument("--include-payload", action="store_true",
                        help="Include reviewed message text and hex in the snapshot")
    parser.add_argument("--latest-limit", type=int, default=50)
    args = parser.parse_args()
    count = export_public_snapshot(
        args.db, args.output, args.message_id, media_manifest=args.media_manifest,
        include_payload=args.include_payload, latest_limit=args.latest_limit,
    )
    print(f"Staged {count} messages in {args.output}")


if __name__ == "__main__":
    main()
