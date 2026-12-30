"""Forward public radio frames to SatNOGS DB's authenticated SiDS API.

Unverified candidates are marked in the version field. Known invalid frames and
identity mismatches are excluded. This does not create Network observations.
"""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ENDPOINT = "https://db.satnogs.org/api/asids/"
HEX_FRAME = re.compile(r"(?:[0-9a-fA-F]{2}){2,2048}\Z")
DECODERS = {"lora", "gr-satellites", "orbcomm", "direwolf"}


def eligible(message):
    verification = message.get("verification") or {}
    satellite = message.get("satellite") or {}
    frame = message.get("payload_hex")
    norad = satellite.get("norad_id")
    if not (
        message.get("decoder_name") in DECODERS
        and verification.get("publication_status") != "technical_only"
        and verification.get("integrity_status") != "failed"
        and verification.get("identity_status") != "mismatch"
        and not verification.get("reasons")
        and type(norad) is int and 0 < norad < 1_000_000
        and isinstance(frame, str) and HEX_FRAME.fullmatch(frame)
    ):
        return False
    try:
        when = datetime.fromisoformat(message["received_at"].replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return False
    return when.tzinfo is not None and when.utcoffset().total_seconds() == 0


def public_frames(root):
    root = Path(root).resolve()
    backfill = root.parent / "satnogs-backfill.json"
    if backfill.is_file():
        historic = json.loads(backfill.read_text(encoding="utf-8"))
        if historic.get("schema_version") != 1 or not isinstance(historic.get("messages"), list):
            raise ValueError("Invalid SatNOGS backfill")
        for message in historic["messages"]:
            if eligible(message):
                yield message
    index = json.loads((root / "index.json").read_text(encoding="utf-8"))
    if index.get("schema_version") != 2 or not isinstance(index.get("pages"), list):
        raise ValueError("Invalid public message index")
    for entry in index["pages"]:
        relative = entry["path"]
        page = (root / relative).resolve()
        if not page.is_relative_to(root) or not page.is_file():
            raise ValueError("Invalid public message page")
        for message in json.loads(page.read_text(encoding="utf-8"))["messages"]:
            if eligible(message):
                yield message


def frame_key(message):
    satellite = message["satellite"]
    data = "|".join((
        str(satellite["norad_id"]), message["received_at"],
        message["payload_hex"].upper(),
    )).encode("ascii")
    return hashlib.sha256(data).hexdigest()


def coordinate(value, positive, negative):
    number = float(value)
    if not -180 <= number <= 180:
        raise ValueError("Invalid station coordinate")
    return f"{abs(number):.4f}{positive if number >= 0 else negative}"


def form(message, source, latitude, longitude):
    verification = message.get("verification") or {}
    verified = (
        verification.get("integrity_status") == "crc_verified"
        and verification.get("identity_status") == "consistent"
    )
    timestamp = datetime.fromisoformat(
        message["received_at"].replace("Z", "+00:00")
    ).astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return {
        "noradID": str(message["satellite"]["norad_id"]),
        "source": source,
        "timestamp": timestamp,
        "frame": message["payload_hex"].upper(),
        "locator": "longLat",
        "latitude": coordinate(latitude, "N", "S"),
        "longitude": coordinate(longitude, "E", "W"),
        "version": "ground-station-sids-1-verified" if verified else "ground-station-sids-1-unverified",
    }


def submit(fields, token):
    request = Request(
        ENDPOINT,
        data=urlencode(fields).encode("ascii"),
        headers={
            "Authorization": "Token " + token,
            "Content-Type": "application/x-www-form-urlencoded",
            "User-Agent": "ground-station-sids/1",
        },
        method="POST",
    )
    with urlopen(request, timeout=20) as response:
        response.read(1024)
        return response.status


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--source", default="kralmurat")
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--latitude")
    parser.add_argument("--longitude")
    parser.add_argument("--run", action="store_true", help="Submit frames; default is preview")
    args = parser.parse_args()

    state = json.loads(args.state.read_text()) if args.state.is_file() else {"schema_version": 1, "sent": {}}
    if state.get("schema_version") != 1 or not isinstance(state.get("sent"), dict):
        raise ValueError("Invalid report state")
    candidates = {frame_key(message): message for message in public_frames(args.messages)}
    pending = [(key, msg) for key, msg in candidates.items() if key not in state["sent"]]
    if not args.run:
        print(f"Reportable frames: {len(candidates)}; pending: {len(pending)}")
        return

    if not 1 <= args.limit <= 500:
        raise ValueError("Invalid report limit")
    pending = pending[:args.limit]

    token = os.environ.get("SATNOGS_API_KEY", "")
    if not token or args.latitude is None or args.longitude is None:
        raise ValueError("SatNOGS token and station coordinates are required")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{2,40}", args.source):
        raise ValueError("Invalid station source")
    latitude = float(args.latitude)
    longitude = float(args.longitude)
    if not -90 <= latitude <= 90:
        raise ValueError("Invalid latitude")
    coordinate(longitude, "E", "W")

    success = 0
    failures = 0
    for key, message in pending:
        try:
            status = submit(form(message, args.source, latitude, longitude), token)
        except (HTTPError, URLError, TimeoutError) as error:
            # Never include the request, response body, or token in logs.
            failures += 1
            code = f" ({error.code})" if isinstance(error, HTTPError) else ""
            print(f"Report {message['id']} deferred: {type(error).__name__}{code}")
            continue
        state["sent"][key] = {"message_id": message["id"], "status": status}
        success += 1
    args.state.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.state.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, sort_keys=True, indent=2) + "\n")
    temporary.replace(args.state)
    print(f"Submitted: {success}; deferred: {failures}; total recorded: {len(state['sent'])}")
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
