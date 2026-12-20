"""Science-first reception priority policy."""

import json
from functools import lru_cache
from pathlib import Path


CATALOG_PATH = (
    Path(__file__).resolve().parent.parent
    / "config"
    / "science_catalog.json"
)

METEOR_IDS = {57166, 59051}

DEFAULT_SCORE = 30
ORBCOMM_SCORE = 10
UNKNOWN_LORA_SCORE = 5
BEACON_SCORE = 1
METEOR_SCORE = 100


@lru_cache(maxsize=1)
def load_catalog():
    with CATALOG_PATH.open() as handle:
        catalog = json.load(handle)

    if catalog.get("schema_version") != 1:
        raise ValueError("Unsupported science catalog version")

    return catalog["satellites"]


def normalize_mode(value):
    return "".join(
        c for c in str(value).upper()
        if c.isalnum()
    )


def task_modes(task):
    modes = task.get("modes") or []

    if isinstance(modes, str):
        try:
            modes = json.loads(modes)
        except ValueError:
            modes = [modes]

    if isinstance(modes, str):
        modes = [modes]

    if not isinstance(modes, (list, tuple, set)):
        modes = []

    normalized = {
        normalize_mode(mode)
        for mode in modes
        if mode
    }

    classification = task.get("mode_classification") or {}

    if isinstance(classification, str):
        try:
            classification = json.loads(classification)
        except (TypeError, ValueError):
            classification = {}

    if isinstance(classification, dict):
        for key in ("modulations", "data_formats", "protocols"):
            values = classification.get(key) or []

            if isinstance(values, str):
                values = [values]

            if isinstance(values, (list, tuple, set)):
                normalized.update(
                    normalize_mode(value)
                    for value in values
                    if value
                )

    return normalized


def science_priority(task, *, event_active=False):
    """Return reception priority without modifying the task."""

    try:
        norad = int(task.get("norad_id") or 0)
        frequency = int(
            task.get("center_frequency_hz") or 0
        )
    except (TypeError, ValueError):
        return DEFAULT_SCORE

    modes = task_modes(task)
    name = str(task.get("satellite_name") or "").upper()

    # Preserve absolute METEOR LRPT priority.
    if (
        norad in METEOR_IDS
        and 137000000 <= frequency <= 138000000
    ):
        return METEOR_SCORE

    satellite = load_catalog().get(str(norad), {})
    scores = []

    for channel in satellite.get("channels", []):

        if not channel.get("enabled", True):
            continue

        if (
            channel.get("status") == "event_required"
            and not event_active
        ):
            continue

        tolerance = channel.get("tolerance_hz", 15000)

        if abs(
            frequency - channel["frequency_hz"]
        ) > tolerance:
            continue

        allowed = {
            normalize_mode(mode)
            for mode in channel.get("modes", [])
        }

        if allowed and not (modes & allowed):
            continue

        score = int(channel["score"])

        if satellite.get("identity_status") == "provisional":
            score = min(score, 60)

        scores.append(score)

    if scores:
        return max(scores)

    if "ORBCOMM" in name or "ORBCOMM" in modes:
        return ORBCOMM_SCORE

    if modes and modes <= {"LORA"}:
        return UNKNOWN_LORA_SCORE

    if modes and modes <= {"CW", "BEACON"}:
        return BEACON_SCORE

    return DEFAULT_SCORE
