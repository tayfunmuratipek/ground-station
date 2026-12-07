import hashlib
import json
import math


def build_signal_key(
    context,
    data_formats=None,
    symbol_rate=None,
):
    """
    Build a deterministic identity for a radio signal.

    Decoder selection, transmitter labels and dynamic
    Doppler corrections are not part of this identity.
    """

    if not isinstance(context, dict):
        raise TypeError("Signal context must be a dictionary")

    norad_id = int(context["norad_id"])
    frequency_hz = float(context["frequency_hz"])

    if norad_id <= 0:
        raise ValueError("NORAD ID must be positive")

    if (
        not math.isfinite(frequency_hz)
        or frequency_hz <= 0
    ):
        raise ValueError(
            "Frequency must be finite and positive"
        )

    modulation = str(
        context["modulation"] or ""
    ).strip().upper()

    protocol = str(
        context["protocol"] or ""
    ).strip().upper()

    if not modulation or not protocol:
        raise ValueError(
            "Modulation and protocol are required"
        )

    if symbol_rate is None:
        symbol_rate = context.get("symbol_rate")

    if symbol_rate is not None:
        symbol_rate = float(symbol_rate)

        if (
            not math.isfinite(symbol_rate)
            or symbol_rate <= 0
        ):
            raise ValueError(
                "Symbol rate must be finite and positive"
            )

    if data_formats is None:
        data_formats = context.get("data_formats")

    if data_formats is None:
        data_formats = []

    if isinstance(data_formats, str):
        data_formats = [data_formats]

    normalized_formats = sorted({
        str(value).strip().upper()
        for value in data_formats
        if value is not None and str(value).strip()
    })

    identity = [
        "signal-v1",
        norad_id,
        frequency_hz,
        modulation,
        protocol,
        symbol_rate,
        normalized_formats,
    ]

    payload = json.dumps(
        identity,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")

    return hashlib.sha256(payload).hexdigest()
