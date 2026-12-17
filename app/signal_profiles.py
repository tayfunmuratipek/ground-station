"""RF passbands required by the supported channelizers."""

NUSAT_1_NORAD_ID = 41557
NUSAT_1_DOWNLINK_HZ = 436_445_000
NUSAT_1_CHANNEL_BANDWIDTH_HZ = 170_000
NUSAT_1_RF_TRANSITION_HZ = 1_000

AX25_AFSK_CHANNEL_BANDWIDTH_HZ = 25_000
AX25_AFSK_RF_TRANSITION_HZ = 1_000


def is_unisat_6_ax25_downlink(context):
    return (
        context.get("norad_id") == 40012
        and context.get("frequency_hz") == 437_421_000
        and context.get("protocol") == "AX25"
        and context.get("modulation") == "FSK"
        and context.get("symbol_rate") in (9_600, "9600")
    )


def resolve_baud(context):
    rate = context.get("symbol_rate")
    if (rate is None and context.get("norad_id") == 52900
            and context.get("frequency_hz") == 436_500_000
            and context.get("protocol") == "AX100" and context.get("modulation") == "FSK"):
        return 2400
    return rate


def channel_profile(context):
    """Return the input passband and minimum output sample rate for known signals."""
    protocol = context.get("protocol")
    modulation = context.get("modulation")
    symbol_rate = resolve_baud(context)
    if (
        context.get("norad_id") == NUSAT_1_NORAD_ID
        and context.get("frequency_hz") == NUSAT_1_DOWNLINK_HZ
        and protocol == "NUSAT"
        and modulation == "FSK"
        and symbol_rate in (None, 40_000, "40000")
    ):
        return NUSAT_1_CHANNEL_BANDWIDTH_HZ, 192_000, NUSAT_1_RF_TRANSITION_HZ

    if protocol == "AUDIO":
        return (25000 if modulation in ("FM","NFM") else 8000),48000,1000
    if protocol == "CW":
        return 2_500, 8_000, 500
    if protocol == "SSTV":
        return 25_000, 48_000, 1_000
    if protocol == "LORA":
        return 140_000, 192_000, 2_000
    if protocol == "LRPT":
        return 150_000, 192_000, 2_000
    if protocol == "ORBCOMM":
        return 16_000, 48_000, 1_000

    # Use the same passband for RF planning and offline Doppler extraction.
    # A missing catalog baud is allowed only on these known SatYAML carriers.
    try:
        rate = float(symbol_rate) if symbol_rate is not None else None
    except (ValueError, TypeError, OverflowError):
        return None
    if (str(protocol).startswith("SATYAML.") and rate and 100 <= rate <= 40000
            and modulation in {"FSK","GFSK","GMSK","MSK","AFSK","BPSK","DBPSK","QPSK","OQPSK"}):
        return max(25000,int(rate*4)), max(48000,int(rate*5)), 1000
    carrier = (context.get("norad_id"), context.get("frequency_hz"))
    if protocol == "AX100" and (carrier in {
        (56749, 435_450_000), (43804, 437_775_000), (43768, 436_600_000),
        (56745, 436_000_000), (56744, 437_800_000), (56746, 436_950_000),
    } or (modulation in {"MSK", "GMSK", "FSK", "GFSK"} and rate in (1200,2400,4800,9600))):
        return 40_000, 96_000, 1_000
    if protocol == "MOBITEX" and modulation == "FSK" and rate == 4800:
        return 40_000, 96_000, 1_000
    if protocol == "AX25":
        if modulation in {"BPSK", "DBPSK"} and rate in (1200,2400,4800,9600):
            return 25_000, 48_000, 1_000
        if modulation in {"FSK", "GFSK", "GMSK", "MSK"}:
            if rate == 19200:
                return 80_000, 120_000, 1_000
            if rate in (1200,2400,4800,9600) or (rate is None and
                    (carrier == (39440, 437_445_000) or
                     (carrier[0] in {46504,46505,46506,46507} and carrier[1] == 435_600_000))):
                return 40_000, 96_000, 1_000
    if is_unisat_6_ax25_downlink(context):
        return 40_000, 96_000, 1_000

    if protocol == "AX25" and modulation == "AFSK":
        try:
            if float(symbol_rate) in (1_200, 1_240, 2_400):
                return AX25_AFSK_CHANNEL_BANDWIDTH_HZ, 48_000, AX25_AFSK_RF_TRANSITION_HZ
        except (OverflowError, TypeError, ValueError):
            pass
    return None
