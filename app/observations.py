"""Additive science index. Keep evidence in messages and use views for historical rows."""
import json
from app.science_priority import load_catalog


def migrate(db):
    db.execute("""CREATE TABLE IF NOT EXISTS science_catalog(
        norad_id INTEGER PRIMARY KEY, name TEXT NOT NULL, definition TEXT NOT NULL)""")
    db.executemany("""INSERT INTO science_catalog VALUES (?,?,?)
        ON CONFLICT(norad_id) DO UPDATE SET name=excluded.name,definition=excluded.definition
        WHERE definition<>excluded.definition""",
        [(int(k),v.get("name",k),json.dumps(v,sort_keys=True)) for k,v in load_catalog().items()])
    db.execute("""CREATE TABLE IF NOT EXISTS observation_index(
        message_id INTEGER PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
        content_class TEXT NOT NULL, content_quality INTEGER CHECK(content_quality BETWEEN 0 AND 100),
        science_value INTEGER CHECK(science_value BETWEEN 0 AND 100), digest TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS observation_digest ON observation_index(digest)")
    db.execute("""CREATE TABLE IF NOT EXISTS scientific_events(
        message_id INTEGER REFERENCES messages(id) ON DELETE CASCADE,
        kind TEXT NOT NULL, event_at TEXT NOT NULL, evidence TEXT NOT NULL,
        PRIMARY KEY(message_id,kind,event_at))""")
    db.execute("""CREATE VIEW IF NOT EXISTS scientific_measurements AS
        SELECT m.id message_id,m.norad_id,m.captured_at received_at,
        json_extract(m.metadata,'$.science_measurements.measured_at') measured_at,
        j.key ordinal,json_extract(j.value,'$.name') field,json_extract(j.value,'$.decoded_value') value,
        json_extract(j.value,'$.unit') unit,json_extract(j.value,'$.calibration_source') source,
        json_extract(j.value,'$.calibration_status') calibration,j.value evidence
        FROM messages m,json_each(CASE WHEN json_valid(m.metadata) THEN m.metadata ELSE '{}' END,
        '$.science_measurements.measurements') j WHERE j.type='object'""")
    columns={r[1] for r in db.execute("PRAGMA table_info(messages)")}
    if {"metadata","protocol","decode_status","norad_id"} <= columns:
        backfill(db)
    for name,kind in (("image_products","Image Recovered"),("audio_products","Audio Recovered"),
                      ("meaningful_messages","Meaningful Content")):
        db.execute(f"""CREATE VIEW IF NOT EXISTS {name} AS SELECT m.id,m.norad_id,m.captured_at,
            o.digest,o.content_quality,o.science_value FROM messages m JOIN observation_index o
            ON m.id=o.message_id WHERE o.content_class='{kind}'""")


def classify(msg):
    from app.live_media import product_type
    import base64, hashlib
    meta=msg.get("metadata") or {}
    text=meta.get("content_text") or {}
    if msg.get("decode_status")!="decoded":
        return ("Signal Detected" if meta.get("signal_detected") is True else "Unconfirmed",0,0,None)
    from app.message_verification import classify as verification
    if verification(msg)["publication_status"] in (
        "technical_only", "unverified_eligible", "raw_transport_eligible", "morse_eligible", "audio_eligible"
    ):
        return ("Frame Decoded",10,0,None)
    if meta.get("satellite_media"):
        try:
            blob=base64.b64decode(meta["satellite_media"],validate=True)
            image = meta.get("image_product")
            meteor_composite = (
                isinstance(image, dict)
                and image.get("algorithm") == "meteor_composite_v1"
            )

            meteor_native = (
                msg.get("norad_id") in (57166, 59051)
                and msg.get("protocol") == "LRPT"
                and isinstance(image, dict)
                and image.get("kind") in ("msu_mr", "infrared")
                and not meteor_composite
            )

            if meteor_composite or meteor_native:
                from app.live_media import verified_weather

                if (
                    msg.get("norad_id") not in (57166, 59051)
                    or msg.get("protocol") != "LRPT"
                    or not verified_weather(blob, meta)
                ):
                    return ("Frame Decoded", 10, 0, None)

            kind = product_type(
                blob,
                meteor_composite=meteor_composite,
                meteor_native=meteor_native,
            )
            digest=hashlib.sha256(blob).hexdigest()
            if kind in ("jpg","png"):
                return ("Image Recovered",85,95 if msg.get("protocol")=="LRPT" else 65,digest)
            if kind=="wav":
                return ("Audio Recovered",60,30,digest)
        except (ValueError,TypeError):
            pass
    if isinstance(text,dict) and text.get("public") is True:
        return ("Meaningful Content",80,50,text.get("digest"))
    if public_readings(meta):
        return ("Scientific Measurement",70,90,None)
    if msg.get("protocol")=="ORBCOMM" or meta.get("satellite_measurements") or meta.get("aprs_telemetry"):
        return ("Payload Parsed",55,15,None)
    return ("Frame Decoded",30,5,None)


def index_message(db,mid,msg):
    db.execute("INSERT OR REPLACE INTO observation_index VALUES(?,?,?,?,?)",(mid,*classify(msg)))


def public_readings(meta):
    import math, re
    report=meta.get("science_measurements")
    if not isinstance(report,dict) or not isinstance(report.get("measurements"),list):
        return []
    items=[]
    for field in report["measurements"][:1024]:
        if not isinstance(field,dict) or field.get("quality_status") in ("questionable","invalid"):
            continue
        category=field.get("category")
        name=field.get("name")
        value=field.get("decoded_value")
        if (category not in ("radiation","gamma","gamma_spectrum","gamma_spectrometer","magnetic_field",
                             "solar_uv","solar_euv","solar_xray","plasma","ionosphere","energetic_particles",
                             "thermal_experiment","light","spectrum","gamma_ray","temperature")
                or not isinstance(name,str) or not re.fullmatch(r"[a-zA-Z0-9._+-]{1,192}", name)
                or type(value) not in (int,float) or not -2**53<value<2**53 or not math.isfinite(value)):
            continue
        source=field.get("provenance") or {}
        if not isinstance(source,dict):
            continue
        item = dict(
            name=name,
            value=value,
            unit=field.get("unit"),
            category=category,
            calibration=field.get("calibration_status"),
            source=field.get("calibration_source"),
            method=source.get("method"),
            verified=field.get("science_verified") is True,
        )

        index = field.get("sample_index")

        if (
            field.get("sample_kind") == "whole_orbit"
            and type(index) is int
            and 0 <= index < 104
        ):
            item["sample_index"] = index
            item["sample_kind"] = "whole_orbit"
            item["measurement_time_status"] = "unknown"

            sequence = field.get("sequence_candidate")
            if type(sequence) is int and sequence >= 0:
                item["sequence_candidate"] = sequence

        items.append(item)
    return items


def science_headline(readings):
    """Prefer counts or temperatures to timestamps and unscaled instrument words."""
    by_name = {r["name"]: r for r in readings}
    for name in ("gamma_count_rate_candidate", "radiation_counts", "counts"):
        r = by_name.get(name)
        if not r or r["category"] not in ("gamma", "radiation", "gamma_ray", "gamma_spectrometer"):
            continue
        value = r["value"]
        if name == "gamma_count_rate_candidate" and r["unit"] == "count/s" and value >= 0:
            return f"Experimental · Gamma detector recorded {value:.5g} counts per second. This is not a dose measurement."
        if r["unit"] == "count" and value >= 0 and int(value) == value:
            return f"Experimental · Radiation detector recorded {int(value)} counts. The dose is unknown."
    historical = {}

    for reading in readings:
        if reading.get("sample_kind") != "whole_orbit":
            continue

        key = (
            reading.get("sequence_candidate"),
            reading["sample_index"],
        )

        historical.setdefault(key, {})[reading["name"]] = reading

    if historical:
        for component in ("panel", "chassis"):
            differences = []

            for sample in historical.values():
                pair = [
                    sample.get(f"{color}_{component}_temperature_c")
                    for color in ("black", "silver")
                ]

                if all(r and r["unit"] == "degC" for r in pair):
                    black, silver = [r["value"] for r in pair]
                    differences.append(abs(black - silver))

            if differences:
                return (
                    f"Experimental · Whole Orbit thermal experiment: "
                    f"{len(differences)} paired {component} samples. "
                    f"Temperature difference "
                    f"{min(differences):.4g}–{max(differences):.4g} °C. "
                    f"Measurement times unknown."
                )

        return (
            f"Experimental · Whole Orbit: "
            f"{len(historical)} historical samples. "
            f"Measurement times unknown."
        )

    for component in ("panel", "chassis"):
        pair = [
            by_name.get(f"{color}_{component}_temperature_c")
            for color in ("black", "silver")
        ]

        if all(r and r["unit"] == "degC" for r in pair):
            black, silver = [r["value"] for r in pair]
            return (
                f"Experimental · Black {component} {black:g} °C, "
                f"silver {component} {silver:g} °C. "
                f"Temperature difference {abs(black-silver):.4g} °C."
            )
    top = next((r for r in readings if r["unit"]), readings[0])
    unit = "°C" if top["unit"] == "degC" else top["unit"] or "(scale unknown)"
    return f"Experimental · {top['name'].replace('_',' ')} {top['value']} {unit}"


def summary(msg, public):
    """Bound the public overview. Raw bytes, voice candidates and local paths stay out."""
    meta=msg["metadata"]
    label,quality,score,_=classify(msg)
    readings=public_readings(meta)
    report=meta.get("science_measurements") or {}
    result=dict(label=label,quality=quality,science_value=score)
    if readings and label == "Scientific Measurement":
        historical = [
            r for r in readings
            if msg.get("norad_id") == 39444
            and r.get("sample_kind") == "whole_orbit"
        ]

        current = [
            r for r in readings
            if not (
                msg.get("norad_id") == 39444
                and r.get("sample_kind") == "whole_orbit"
            )
        ]

        result.update(
            readings=current[:32],
            measurement_count=len(readings),
            measured_at=report.get("measured_at"),
            measurement_categories=sorted({
                r["category"] for r in readings
            }),
        )

        if historical:
            result.update(
                historical_measurement_count=len(historical),
                historical_measurement_time_status="unknown",
            )

        if not public.get("media") and not public.get("content_type"):
            public["decoded_message"]=science_headline(readings)
    elif label in ("Image Recovered","Audio Recovered") and not public.get("media"):
        result=dict(label="Frame Decoded",quality=30,science_value=5)
    return result


def backfill(db):
    """Populate missing historical index rows without modifying messages or publication receipts."""
    from app.content import interpret
    for mid,norad,protocol,data in db.execute("""
        SELECT m.id,m.norad_id,m.protocol,m.metadata FROM messages m
        LEFT JOIN observation_index o ON o.message_id=m.id
        WHERE o.message_id IS NULL AND m.decode_status='decoded' AND json_valid(m.metadata)
    """):
        meta=json.loads(data)
        if not isinstance(meta,dict):
            continue
        msg=dict(norad_id=norad,protocol=protocol,metadata=meta,decode_status="decoded")
        try:
            interpret(msg)
            index_message(db,mid,msg)
        except (ValueError,TypeError,AttributeError,OverflowError):
            continue
