from app.signal_profiles import resolve_baud
from app.mode_normalizer import normalize_modes
from app.science_priority import EQSL_IDS
from app.orbcomm_decoder import orbcomm_frequency
from app.signal_identity import build_signal_key


def _distinct_signals(contexts):
    """Deduplicate within this segment only, before dispatch or IQ validation."""
    if len(contexts) < 2:
        return contexts

    seen = set()
    known_rates = set()
    candidates = []
    for context in contexts:
        try:
            key = build_signal_key(context)
        except (ValueError, TypeError, OverflowError):
            # Leave invalid metadata to existing validation. It cannot
            # suppress a usable catalog entry.
            candidates.append((None, context))
            continue
        if key in seen:
            continue
        seen.add(key)
        if context["symbol_rate"] is not None:
            # A missing baud rate is not another transmission. Preserve every
            # explicit rate, including multiple modes on one carrier.
            known_rates.add(build_signal_key(dict(context, symbol_rate=None)))
        candidates.append((key, context))

    return [context for key, context in candidates if key not in known_rates]


def build_decoder_contexts(segment):
    """
    Build one decoder context per distinct signal with unambiguous
    satellite, frequency, modulation and protocol metadata.
    """
    if not isinstance(segment, dict):
        raise TypeError("segment must be a dictionary")

    contexts = []
    orbcomm_channels = set()

    for transmitter in segment.get("transmitters", []):
        if not isinstance(transmitter, dict):
            continue

        norad_id = transmitter.get("norad_id")
        satellite_name = transmitter.get("satellite_name")

        frequency_type = str(
            transmitter.get("frequency_type") or ""
        ).strip().lower()

        if frequency_type != "exact":
            continue

        try:
            norad_id = int(norad_id)
            low_hz = float(transmitter["low_hz"])
            high_hz = float(transmitter["high_hz"])
        except (KeyError, TypeError, ValueError):
            continue

        if (
            norad_id <= 0
            or low_hz <= 0
            or low_hz != high_hz
            or not satellite_name
        ):
            continue

        # Installed MTCUBE-2 YAML points to the catalog's GREENCUBE ID.
        if norad_id == 53109 and "GREENCUBE" in str(satellite_name).upper():
            continue
        # AISTECHSAT-2 SatYAML only defines 436.600 MHz.
        if norad_id == 43768 and low_hz != 436_600_000:
            continue
        if norad_id in (57166, 59051) and low_hz in (137100000, 137900000, 137912500):
            contexts.append(dict(norad_id=norad_id, satellite_name=str(satellite_name),
                                 frequency_hz=low_hz, modulation="OQPSK", protocol="LRPT",
                                 data_formats=["LRPT"], symbol_rate=None,
                                 transmitter_name=transmitter.get("transmitter_name")))
            continue
        if norad_id == 61781 and low_hz == 436_210_000:
            contexts.append(dict(norad_id=norad_id, satellite_name=str(satellite_name),
                                 frequency_hz=low_hz, modulation="BPSK", symbol_rate=9600,
                                 protocol="SATYAML.CCSDS CONCATENATED", data_formats=["SSDV"],
                                 transmitter_name="9k6 BPSK SSDV"))
            continue
        # JAMSAT specifies AX.25 GMSK alongside a separate CW beacon.
        # Mixed AMSAT labels do not identify a unique protocol.
        if norad_id == 68796 and low_hz == 436_830_000:
            for mode, protocol, baud in (("GMSK", "AX25", 4800), ("CW", "CW", None)):
                contexts.append(dict(norad_id=norad_id, satellite_name=str(satellite_name),
                                     frequency_hz=low_hz, modulation=mode, protocol=protocol,
                                     data_formats=[], symbol_rate=baud,
                                     transmitter_name=transmitter.get("transmitter_name")))
            continue
        # CONNECTA T1.2: observed 1k2 beacon and catalogued 4k8 telemetry.
        if norad_id == 55012 and low_hz == 401_525_000:
            for baud in (1200, 4800):
                contexts.append(dict(
                    norad_id=norad_id,
                    satellite_name=str(satellite_name),
                    frequency_hz=low_hz,
                    modulation="FSK",
                    protocol="AX25",
                    data_formats=[],
                    symbol_rate=baud,
                    transmitter_name=transmitter.get("transmitter_name"),
                ))
            continue

        # SAMSAT-IONOSPHERE: catalogued 437.400 MHz FSK 1200 AX.25 beacon.
        # External catalogs may omit structured modulation and framing.
        if norad_id == 61784 and low_hz == 437_400_000:
            contexts.append(dict(
                norad_id=norad_id,
                satellite_name=str(satellite_name),
                frequency_hz=low_hz,
                modulation="FSK",
                protocol="AX25",
                data_formats=[],
                symbol_rate=1200,
                transmitter_name=transmitter.get("transmitter_name"),
            ))
            continue

        # FORESAIL-1 PRIME experimental receiver profile.
        if norad_id == 66778 and low_hz == 437_125_000:
            contexts.append(dict(
                norad_id=norad_id,
                satellite_name=str(satellite_name),
                frequency_hz=low_hz,
                modulation="FSK",
                protocol="SATYAML.FORESAIL-1",
                data_formats=[],
                symbol_rate=9600,
                transmitter_name=transmitter.get("transmitter_name"),
            ))
            continue

        nominal = orbcomm_frequency(norad_id, low_hz)
        if nominal is not None:
            low_hz = nominal
            signal = (norad_id, low_hz)
            if signal not in orbcomm_channels:
                orbcomm_channels.add(signal)
                contexts.append({
                    "norad_id": norad_id, "satellite_name": str(satellite_name),
                    "frequency_hz": low_hz, "modulation": "SDPSK",
                    "protocol": "ORBCOMM", "data_formats": [], "symbol_rate": 4800,
                    "transmitter_name": transmitter.get("transmitter_name"),
                })
            continue

        labels = [
            transmitter.get("mode"),
            transmitter.get("modulation"),
            transmitter.get("framing"),
        ]
        labels = [label for label in labels if label]

        classification = normalize_modes(labels)

        modulations = classification["modulations"]
        protocols = classification["protocols"]

        # Explicitly catalogued standalone modes on e-QSL carriers.
        # Do not infer packet framing from mixed modulation labels.
        if norad_id in EQSL_IDS:
            # AO-73 uses a single 1200 Bd DBPSK/AO-40 FEC chain.
            # Do not lose that profile when only the mixed AMSAT row remains.
            if (norad_id == 39444 and low_hz == 145935000
                    and {"BPSK", "DBPSK"}.intersection(modulations)):
                contexts.append(dict(
                    norad_id=norad_id, satellite_name=str(satellite_name),
                    frequency_hz=low_hz, modulation="DBPSK",
                    protocol="SATYAML.AO-40 FEC", data_formats=[],
                    symbol_rate=1200, transmitter_name="1k2 BPSK downlink",
                ))
                continue

            # 436.830 is also ARICA-2. Do not assign its CW to KOSEN.
            if norad_id == 68793 and low_hz == 436830000:
                continue
            alternatives = []

            if "CW" in modulations:
                alternatives.append(("CW", "CW", []))

            if "SSTV" in classification["data_formats"]:
                alternatives.append(("FM", "SSTV", ["SSTV"]))

            for modulation, protocol, formats in alternatives:
                contexts.append(dict(
                    norad_id=norad_id,
                    satellite_name=str(satellite_name),
                    frequency_hz=low_hz,
                    modulation=modulation,
                    protocol=protocol,
                    data_formats=formats,
                    symbol_rate=None,
                    transmitter_name=transmitter.get("transmitter_name"),
                ))

            if alternatives:
                remaining = [m for m in modulations if m not in ("CW", "FM", "NFM")]
                if len(remaining) != 1 or len(protocols) != 1:
                    continue
                modulations = remaining
                classification["data_formats"] = [
                    fmt for fmt in classification["data_formats"] if fmt != "SSTV"
                ]

        if not protocols and modulations in (["CW"], ["LORA"]):
            protocols = modulations
        elif (not protocols and classification["data_formats"] == ["SSTV"]
              and set(modulations) <= {"NFM", "FM"}):
            modulations, protocols = ["FM"], ["SSTV"]
        if (not protocols and not classification["data_formats"] and len(modulations)==1
                and modulations[0] in {"FM","NFM","USB","LSB","SSB"}
                and not transmitter.get("framing") and not transmitter.get("baudrate")):
            protocols = ["AUDIO"]
        if protocols == ["AX25"] and not modulations and "APRS" in " ".join(map(str, labels)).upper():
            if transmitter.get("baudrate") in (None,1200,"1200"):
                modulations = ["AFSK"]
                classification["symbol_rates_baud"] = [1200]
        if not protocols and transmitter.get("source")=="gr_satellites" and transmitter.get("framing"):
            protocols=["SATYAML."+str(transmitter["framing"]).upper()]
        if len(modulations) != 1 or len(protocols) != 1:
            continue

        symbol_rate = transmitter.get("baudrate")

        if symbol_rate is None:
            rates = classification["symbol_rates_baud"]
            if len(rates) == 1:
                symbol_rate = rates[0]

        context = {
            "norad_id": norad_id,
            "satellite_name": str(satellite_name),
            "frequency_hz": low_hz,
            "modulation": modulations[0],
            "protocol": protocols[0],
            "data_formats": classification["data_formats"],
            "symbol_rate": symbol_rate,
            "transmitter_name": transmitter.get("transmitter_name"),
        }

        context["symbol_rate"] = resolve_baud(context)
        contexts.append(context)

    return _distinct_signals(contexts)


def installed_contexts(contexts, registry):
    """Filter catalog alternatives against the actual installation before opening IQ."""
    from app.transmitter_match import match
    if registry.get("audio") is None:
        contexts = [ctx for ctx in contexts if ctx["protocol"] != "AUDIO"]
    gr = registry.get("gr-satellites")
    if gr is None or gr.waveforms is None:
        return contexts
    result = []
    for ctx in contexts:
        matches = registry.find_compatible(
            norad_id=ctx["norad_id"], frequency_hz=ctx["frequency_hz"],
            protocols=[ctx["protocol"]], modulations=[ctx["modulation"]],
            symbol_rate=ctx["symbol_rate"], data_formats=ctx["data_formats"])
        if not matches:
            continue
        if matches[0].name == "gr-satellites":
            _, baud = match(gr.waveforms[ctx["norad_id"]], ctx["frequency_hz"],
                            [ctx["protocol"]], [ctx["modulation"]], ctx["symbol_rate"])
            ctx = dict(ctx, symbol_rate=baud)
        result.append(ctx)
    return _distinct_signals(result)

def with_image_carrier(transmitters, center, rate):
    """Reuse an overlapping AO-123 segment, with room for filter and Doppler."""
    result = list(transmitters)
    if rate and abs(center - 436_210_000) + 35_000 <= rate / 2:
        for tx in transmitters:
            if (isinstance(tx, dict) and str(tx.get("norad_id")) == "61781"
                    and tx.get("low_hz") == 435_400_000 and tx.get("high_hz") == 435_400_000):
                result.append(dict(tx, low_hz=436_210_000, high_hz=436_210_000,
                                   frequency_type="exact"))
                break
    return result
