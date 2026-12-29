"""Restrict a live pass to one contiguous stretch of unobstructed sky."""
from datetime import timedelta
import logging
import numpy as np


def visible_span(start, end, elevations, azimuths, sector):
    west_start, west_end, minimum = sector
    elevations, azimuths = np.asarray(elevations), np.asarray(azimuths)
    inside = ((azimuths >= west_start) & (azimuths <= west_end) if west_start <= west_end
              else (azimuths >= west_start) | (azimuths <= west_end))
    good = inside & (elevations >= minimum)
    edges = np.flatnonzero(np.diff(good.astype(int), prepend=0, append=0))
    step = (end - start) / (len(good)-1)
    for first, stop in edges.reshape(-1, 2):
        if stop-first >= 2:
            return start + int(first)*step, min(end, start + int(stop-1)*step)
    return None


def visible_tasks(tasks, tracker, now, parse, sector):
    cache = {}
    for task in tasks:
        start, end = max(now, parse(task["rise_at"])), parse(task["set_at"])
        if end <= start or end-start > timedelta(seconds=1200):
            continue
        norad = task["norad_id"]
        key = norad, start, end
        if key not in cache:
            cache[key] = None
            try:
                count = int(np.ceil((end-start).total_seconds()/5))
                times = tracker.timescale.from_datetimes(
                    [start+(end-start)*i/count for i in range(count+1)])
                el, az, _ = (tracker.satellites[norad]-tracker.observer).at(times).altaz()
                cache[key] = visible_span(start, end, el.degrees, az.degrees, sector)
            except Exception:
                logging.getLogger(__name__).warning("Visibility unavailable NORAD=%s", norad, exc_info=True)
                # Missing orbital elements must not silently erase any of the
                # channels sharing this pass.
                cache[key] = False
        if cache[key] is False:
            yield task
            continue
        if cache[key]:
            if norad in (57166, 59051):
                # Require a usable southern arc, then retain the whole LRPT
                # pass so image lines are not cut at the sector boundary.
                yield task
                continue
            a, b = cache[key]
            yield dict(task, original_rise=task.get("original_rise",task["rise_at"]), original_set=task["set_at"],
                       rise_at=a.isoformat(), set_at=b.isoformat())
