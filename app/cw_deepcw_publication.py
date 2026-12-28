"""Conservative publication policy for DeepCW reception candidates."""

import re

IDENTITIES = {
    68795: ("JS1YRU", "ORIGAMI2"),
    68796: ("JS1YSD", "ARICA2"),
}


def eligible(message, metadata, recovery):
    if message.get("message_type") != "morse_candidate":
        return False

    if message.get("decode_status") != "decoded":
        return False

    if metadata.get("continuous_recording") is not True:
        return False

    if not isinstance(recovery, dict):
        return False

    if recovery.get("recovery_method") != "deepcw_narrow":
        return False

    if recovery.get("model") != "DeepCW-narrow":
        return False

    if recovery.get("verified") is not False:
        return False

    if recovery.get("partial") is not True:
        return False

    text = recovery.get("text")

    if not isinstance(text, str):
        return False

    if message.get("message_content") != text:
        return False

    alphabet = r"[A-Z0-9 .-]{5,50000}" if message.get("norad_id") == 68792 else r"[A-Z0-9 ]{5,50000}"
    if not re.fullmatch(alphabet, text):
        return False

    identity = IDENTITIES.get(message.get("norad_id"))

    if identity is None:
        from app.eqsl import candidate

        if message.get("norad_id") in (68792, 68797, 68798):
            return candidate(message, recovery)

        return generic_identity(message, text)

    callsign, satellite = identity

    pattern = (
        rf"(?<![A-Z0-9]){re.escape(callsign)}"
        rf"\s+{re.escape(satellite)}(?![A-Z0-9])"
    )

    return re.search(pattern, text) is not None


def generic_identity(message, text):
    """Recognize general CW satellite identities without e-QSL restrictions."""
    name = message.get("satellite_name")

    if not isinstance(name, str):
        return False

    name = name.upper().strip()

    for alias in re.split(r"\s*&\s*|\s*/\s*", name):
        identity = re.sub(r"[^A-Z0-9]", "", alias)

        if len(identity) < 5:
            continue

        pattern = (
            r"(?<![A-Z0-9])"
            + r"[ -]*".join(map(re.escape, identity))
            + r"(?![A-Z0-9])"
        )

        if re.search(pattern, text):
            return True

    return False
