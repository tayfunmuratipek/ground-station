from app.mode_normalizer import normalize_modes
from app.orbcomm_decoder import orbcomm_frequency


def build_decoder_contexts(segment):
    """
    Build one decoder context per transmitter with unambiguous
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

        contexts.append(context)

    return contexts
