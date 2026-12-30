"""Check whether a previously submitted public frame is indexed by SatNOGS DB."""

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def main():
    messages = json.loads(Path("web/data/public/satnogs-backfill.json").read_text())["messages"]
    sample = max(
        (message for message in messages if message["satellite"]["norad_id"] == 62686),
        key=lambda message: message["received_at"],
    )
    when = datetime.fromisoformat(sample["received_at"])
    query = urlencode({
        "satellite": "62686",
        "start": (when - timedelta(minutes=1)).astimezone(timezone.utc).isoformat(),
        "end": (when + timedelta(minutes=1)).astimezone(timezone.utc).isoformat(),
    })
    request = Request(
        "https://db.satnogs.org/api/telemetry/?" + query,
        headers={"Authorization": "Token " + os.environ["SATNOGS_API_KEY"]},
    )
    with urlopen(request, timeout=30) as response:
        payload = json.load(response)
    matches = [
        item for item in payload.get("results", [])
        if item.get("frame", "").upper() == sample["payload_hex"].upper()
    ]
    result = {
        "message_id": sample["id"],
        "found": bool(matches),
        "rows_in_window": len(payload.get("results", [])),
        "observer": matches[0].get("observer") if matches else None,
        "app_source": matches[0].get("app_source") if matches else None,
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }
    out = Path(os.environ["STATE_DIR"]) / "verification.json"
    out.write_text(json.dumps(result, indent=2) + "\n")
    print("SatNOGS readback: " + ("frame found" if matches else "frame absent"))


if __name__ == "__main__":
    main()
