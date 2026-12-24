"""Publication evidence for unverified received audio."""

import base64
import io
import re
import wave


AUDIO_STATUSES = frozenset({
    "morse_eligible",
    "audio_eligible",
})


def evidence(message):
    meta = message.get("metadata") or {}

    if not isinstance(meta, dict):
        return None

    decoder = message.get("decoder")
    protocol = str(message.get("protocol") or "").upper()

    if (decoder, protocol) not in {
        ("cw", "CW"),
        ("audio", "AUDIO"),
    }:
        return None

    if meta.get("verified") is not False:
        return None

    if meta.get("audio_source") != "received_iq":
        return None

    blob = meta.get("satellite_media")

    if not isinstance(blob, str) or len(blob) > 5600000:
        return None

    try:
        from app.live_media import product_type, attachment

        data = base64.b64decode(blob, validate=True)

        if product_type(data) != "wav":
            return None

        with wave.open(io.BytesIO(data), "rb") as wav:
            if (
                wav.getnchannels() != 1
                or wav.getsampwidth() != 2
                or wav.getframerate() != 8000
                or not 16000 <= wav.getnframes() <= 960000
            ):
                return None

        media = attachment(data)

    except (ValueError, TypeError, KeyError, EOFError, wave.Error):
        return None

    analysis = meta.get("audio_analysis") or {}

    if not isinstance(analysis, dict):
        return None

    recovery = meta.get("cw_recovery")

    if recovery is not None:
        if not isinstance(recovery, dict):
            return None

        text = recovery.get("text")

        if not isinstance(text, str):
            return None

        if not re.fullmatch(r"[A-Z0-9 ]{5,256}", text):
            return None

        if len(set(text.replace(" ", ""))) < 3:
            return None

        if recovery.get("verified") is not False:
            return None

        if recovery.get("partial") is not True:
            return None

        support = recovery.get("support_count")
        variants = recovery.get("parameter_variants")
        timing = recovery.get("timing")

        if type(support) is not int or support < 3:
            return None

        if type(variants) is not int or variants < 3:
            return None

        if type(timing) not in (int, float) or not .75 <= timing <= 1:
            return None

        if decoder == "audio" and (
            analysis.get("classification") != "morse_candidate"
            or analysis.get("publish_candidate") is not True
            or analysis.get("verified") is not False
            or analysis.get("cw_recovery") != recovery
        ):
            return None

        content = message.get("message_content")

        if content is not None and content != text:
            return None

        return {
            "publication_status": "morse_eligible",
            "classification": "morse_candidate",
            "decoded_message": text,
            "media": [media],
        }

    if decoder != "audio":
        return None

    kind = analysis.get("classification")

    descriptions = {
        "speech_candidate": "Possible voice transmission",
        "modulated_signal_candidate": "Modulated audio signal",
    }

    if (
        kind not in descriptions
        or analysis.get("publish_candidate") is not True
        or analysis.get("verified") is not False
    ):
        return None

    content = message.get("message_content")

    if content is not None and content != descriptions[kind]:
        return None

    return {
        "publication_status": "audio_eligible",
        "classification": kind,
        "decoded_message": descriptions[kind],
        "media": [media],
    }
