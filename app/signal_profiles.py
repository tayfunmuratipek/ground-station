"""RF passbands required by the supported channelizers."""

NUSAT_1_NORAD_ID = 41557
NUSAT_1_DOWNLINK_HZ = 436_445_000
NUSAT_1_CHANNEL_BANDWIDTH_HZ = 170_000
NUSAT_1_RF_TRANSITION_HZ = 1_000

AX25_AFSK_CHANNEL_BANDWIDTH_HZ = 25_000
AX25_AFSK_RF_TRANSITION_HZ = 1_000


def channel_profile(context):
    """Return the input passband and minimum output sample rate for known signals."""
    protocol = context.get("protocol")
    modulation = context.get("modulation")
    symbol_rate = context.get("symbol_rate")
    if (
        context.get("norad_id") == NUSAT_1_NORAD_ID
        and context.get("frequency_hz") == NUSAT_1_DOWNLINK_HZ
        and protocol == "NUSAT"
        and modulation == "FSK"
        and symbol_rate in (None, 40_000, "40000")
    ):
        return NUSAT_1_CHANNEL_BANDWIDTH_HZ, 192_000, NUSAT_1_RF_TRANSITION_HZ

    if protocol == "AX25" and modulation == "AFSK":
        try:
            if float(symbol_rate) == 1_200:
                return AX25_AFSK_CHANNEL_BANDWIDTH_HZ, 48_000, AX25_AFSK_RF_TRANSITION_HZ
        except (OverflowError, TypeError, ValueError):
            pass
    return None
