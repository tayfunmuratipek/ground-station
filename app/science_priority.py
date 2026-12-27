"""Science-first reception priority policy."""

import json
from functools import lru_cache
from pathlib import Path


CATALOG_PATH = (
    Path(__file__).resolve().parent.parent
    / "config"
    / "science_catalog.json"
)
VHF_TRIAL_PATH = CATALOG_PATH.with_name("vhf_trial_channels.json")
VHF_TRIAL_SCORE = 65

METEOR_IDS = {57166, 59051}

EQSL_IDS = frozenset({
    68792,  # FSI-SAT2
    68798,  # MAGNARO-II
    68797,  # WASEDA-SAT-ZERO-II
    39444,  # FUNcube-1
    7530,   # AO-7
    68793,  # KOSEN-2R
})

DEFAULT_SCORE = 30
ORBCOMM_SCORE = 0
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


@lru_cache(maxsize=1)
def load_vhf_trials():
    with VHF_TRIAL_PATH.open() as handle:
        trials = json.load(handle)
    if trials.get("schema_version") != 1:
        raise ValueError("Unsupported VHF trial catalog version")
    return trials["satellites"]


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


def is_vhf_trial_channel(task):
    try:
        norad = str(int(task.get("norad_id") or 0))
        frequency = int(task.get("center_frequency_hz") or task.get("frequency_hz") or 0)
    except (TypeError, ValueError):
        return False
    trial = load_vhf_trials().get(norad, {})
    if norad in {"57166", "59051"} or "ORBCOMM" in str(trial.get("name") or "").upper():
        return False
    for channel in trial.get("channels", []):
        low, high = channel["low_hz"], channel["high_hz"]
        if high - low <= 25_000 and low - 15_000 <= frequency <= high + 15_000:
            return True
    return False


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

    if "SSTV" in modes:
        from app.image_products import active_sstv
        if active_sstv(task):
            return METEOR_SCORE - 1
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

    # A catalog's "active" flag is not proof of a signal or science data.
    # Try exact narrowband VHF channels below confirmed science targets.
    if is_vhf_trial_channel(task):
        return VHF_TRIAL_SCORE

    if modes and modes <= {"LORA"}:
        return UNKNOWN_LORA_SCORE

    if modes and modes <= {"CW", "BEACON"}:
        return BEACON_SCORE

    return DEFAULT_SCORE


def decode_job_priority(job):
    """Score an individual decode job using its actual signal context."""
    decoder = str(job.get("decoder_name") or "").lower()

    if decoder == "satdump":
        return METEOR_SCORE

    if decoder == "orbcomm":
        return ORBCOMM_SCORE

    context = job.get("decode_context") or {}

    if isinstance(context, str):
        try:
            context = json.loads(context)
        except (TypeError, ValueError):
            context = {}

    if not isinstance(context, dict):
        context = {}

    nested_context = context.get("context")

    if isinstance(nested_context, dict):
        context = {
            **context,
            **nested_context,
        }

    formats = context.get("data_formats") or []

    if isinstance(formats, str):
        formats = [formats]

    if not isinstance(formats, (list, tuple, set)):
        formats = []

    modes = [
        context.get("modulation"),
        context.get("protocol"),
        *formats,
    ]

    if decoder == "cw":
        modes.append("CW")

    if decoder == "lora":
        modes.append("LORA")

    if decoder == "sstv":
        modes.append("SSTV")

    return science_priority({
        "norad_id": job.get("norad_id") or context.get("norad_id"),
        "satellite_name": context.get("satellite_name"),
        "center_frequency_hz": context.get("frequency_hz"),
        "modes": [mode for mode in modes if mode],
    })


def protected_science_norad_ids():
    """Return satellites eligible for scientific IQ preservation."""
    protected = set()

    for norad, satellite in load_catalog().items():
        if satellite.get("enabled", True) is False:
            continue

        for channel in satellite.get("channels", []):
            if channel.get("enabled", True) is False:
                continue

            if channel.get("status") == "event_required":
                continue

            if channel.get("score", 0) >= 60:
                protected.add(int(norad))
                break

    return frozenset(protected)
