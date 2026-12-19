"""Known satellite identity conflicts."""


def has_identity_conflict(
    norad_id, satellite_name, low_hz, high_hz
):
    """Reject the known GREENCUBE/MTCUBE-2 mismatch."""

    if norad_id is None or low_hz is None or high_hz is None:
        return False

    name = str(satellite_name or "").upper()

    return (
        norad_id == 53109
        and ("GREENCUBE" in name or "IO-117" in name)
        and low_hz <= 436750000 <= high_hz
    )
