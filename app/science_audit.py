"""Audit catalog coverage against jobs actually dispatched for each live IQ."""
from app.science_priority import load_catalog, normalize_mode


def gaps(targets, jobs, center, rate):
    if not center or not rate:
        return []
    missing = set()
    for target in targets:
        n = target["norad"]
        for channel in load_catalog().get(str(n), {}).get("channels", []):
            if not channel.get("enabled", True) or channel.get("status") == "event_required":
                continue
            freq = channel["frequency_hz"]
            tolerance = channel.get("tolerance_hz", 15000)
            # Check scheduled channels only, plus the two explicit in-band expansions.
            if n not in (57166, 59051, 61781) and abs((target["hz"] or 0) - freq) > tolerance:
                continue
            margin = 100000 if n in (57166, 59051) else 35000
            if abs(center - freq) + margin > rate / 2:
                continue
            modes = {normalize_mode(m) for m in channel.get("modes", [])}
            rates = channel.get("baudrates") or []
            for job in jobs:
                if job["norad"] != n or abs((job["hz"] or 0) - freq) > tolerance:
                    continue
                actual = {normalize_mode(job[k]) for k in ("modulation", "protocol")}
                if modes and not modes.intersection(actual):
                    continue
                if not rates or job["baud"] in rates:
                    break
            else:
                missing.add(f"Missing decoder job · NORAD {n} · {freq/1e6:g} MHz · "
                            + ("/".join(sorted(modes)) or "catalog channel"))
    return sorted(missing)
