"""Use the same bounded candidate interval for planning and the public outlook."""
from datetime import datetime, timedelta, timezone


def utc(value):
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def live_window(task):
    start, end = utc(task['rise_at']), utc(task['set_at'])
    if end - start <= timedelta(minutes=20):
        return task
    # Anchor to set, never to the moving planner clock. Keep original task identity.
    return dict(task, original_rise=task['rise_at'], original_set=task['set_at'],
                rise_at=(end - timedelta(minutes=10)).isoformat())
