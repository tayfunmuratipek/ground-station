"""Identity and short-arc checks for ORBCOMM broadcast ephemerides."""
import math


def identity(fields):
    return fields["satellite_id"], fields["gps_week"], fields["gps_seconds_of_week"]


def compatible(a, b):
    ra, wa, sa = identity(a)
    rb, wb, sb = identity(b)
    dt = abs((wa - wb) * 604800 + sa - sb)
    if ra != rb or dt > 60:
        return True
    lat1, lat2 = map(math.radians, (a["latitude_deg"], b["latitude_deg"]))
    delta = math.radians(a["longitude_deg"] - b["longitude_deg"])
    h = math.sin((lat1-lat2)/2)**2 + math.cos(lat1)*math.cos(lat2)*math.sin(delta/2)**2
    distance = 12742 * math.asin(math.sqrt(min(1, h)))
    return (distance <= 10 * dt + 15
            and abs(a["altitude_km"] - b["altitude_km"]) <= 5 + dt
            and abs(a["speed_km_s"] - b["speed_km_s"]) <= .1 + .02 * dt)


def merge(profiles, counts):
    from app.orbcomm_decoder import orbit_fields

    groups = {}
    rejected = set()
    for profile, messages in profiles:
        for msg in messages:
            raw = bytes.fromhex(msg["payload_hex"])
            fields = orbit_fields(raw)
            if fields is None:
                continue
            key = identity(fields)
            row = groups.setdefault(key, {
                **msg, "payload_hex": raw.hex(),
                "metadata": {**msg["metadata"], "orbcomm_ephemeris": fields, "profiles": []},
            })
            if row["payload_hex"] != raw.hex():
                rejected.add(key)
            elif profile not in row["metadata"]["profiles"]:
                row["metadata"]["profiles"].append(profile)
    # Quarantine both sides of an unresolved conflict, never vote by trial count.
    keys = sorted(groups.keys() - rejected)
    for i, key in enumerate(keys):
        for other in keys[i+1:]:
            if key[0] != other[0] or (other[1]-key[1])*604800 + other[2]-key[2] > 60:
                break
            if not compatible(groups[key]["metadata"]["orbcomm_ephemeris"],
                              groups[other]["metadata"]["orbcomm_ephemeris"]):
                rejected.update((key, other))
    counts["conflicts"] = len(rejected)
    return [row for key, row in groups.items() if key not in rejected]
