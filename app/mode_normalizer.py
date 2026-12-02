
import re
from typing import Any


MODULATION_RULES = {
    "FM": r"(?<![A-Z])FMN?(?![A-Z])",
    "AFSK": r"AFSK",
    "GFSK": r"(?<![A-Z])GFSK(?![A-Z])",
    "GMSK": r"(?<![A-Z])GMSK(?![A-Z])",
    "FSK": r"(?<![A-Z])FSK(?![A-Z])",
    "MSK": r"(?<![A-Z])MSK(?![A-Z])",
    "BPSK": r"(?<![A-Z])BPSK(?![A-Z])",
    "QPSK": r"(?<![A-Z])QPSK(?![A-Z])",
    "OQPSK": r"(?<![A-Z])OQPSK(?![A-Z])",
    "DPSK": r"(?<![A-Z])DPSK(?![A-Z])",
    # Additional PSK variants
    "DQPSK": r"(?<![A-Z])DQPSK(?![A-Z])",
    "DBPSK": r"(?<![A-Z])DBPSK(?![A-Z])",
    "SQPSK": r"(?<![A-Z])SQPSK(?![A-Z])",

    # Quadrature amplitude modulation
    "QAM": r"(?<![A-Z])(?:\d+\s*-\s*)?QAM(?![A-Z])",

    # Additional frequency and amplitude modulation
    "FFSK": r"(?<![A-Z])FFSK(?![A-Z])",
    "MFSK": r"(?<![A-Z])MFSK(?![A-Z])",
    "OFDM": r"(?<![A-Z])OFDM(?![A-Z])",
    "ASK": r"(?<![A-Z])ASK(?![A-Z])",
    "AM": r"(?<![A-Z])AM(?![A-Z])",
    "NFM": r"(?<![A-Z])NFM(?![A-Z])",
    "LSB": r"(?<![A-Z])LSB(?![A-Z])",
    "GPSK": r"(?<![A-Z])GPSK(?![A-Z])",
    "PPM": r"(?<![A-Z])PPM(?![A-Z])",
    "PSK_GENERIC": r"(?<![A-Z])PSK(?![A-Z])",
    "SSB": r"(?<![A-Z])SSB(?![A-Z])",
    "USB": r"(?<![A-Z])USB(?![A-Z])",
    "DSB": r"(?<![A-Z])DSB(?![A-Z])",
    "CW": r"(?<![A-Z])CW(?![A-Z])",
    "LORA": r"(?<![A-Z])LORA(?![A-Z])",
}

PROTOCOL_RULES = {
    "AX100": r"AX\.100",
    "AX25": r"AX\.25|\bAPRS\b",
    "WSJT": r"(?<![A-Z])WSJT(?![A-Z])",
    "FT8": r"(?<![A-Z])FT8(?![A-Z])",
    "SIDLOC": r"(?<![A-Z])SIDLOC(?![A-Z])",
    "DOKA": r"(?<![A-Z])DOKA(?![A-Z])",
    "CERTO": r"(?<![A-Z])CERTO(?![A-Z])",
    "DSTAR": r"(?<![A-Z])D[- ]?STAR(?![A-Z])",
    "MOBITEX": r"(?<![A-Z])MOBITEX(?![A-Z])",
    "PACKET": r"(?<![A-Z])PACKET(?![A-Z])",
}

DATA_FORMAT_RULES = {
    "SSTV": r"(?<![A-Z])SSTV(?![A-Z])",
    "SSDV": r"(?<![A-Z])SSDV(?![A-Z])",
    "APT": r"(?<![A-Z])APT(?![A-Z])",
    "LRPT": r"(?<![A-Z])LRPT(?![A-Z])",
    "HRPT": r"(?<![A-Z])HRPT(?![A-Z])",
    "AHRPT": r"(?<![A-Z])AHRPT(?![A-Z])",
    "DVB_S2": r"DVB[- ]?S2",
    "RTTY": r"(?<![A-Z])RTTY(?![A-Z])|(?<=BD)RTTY(?![A-Z])",
    "DATV": r"(?<![A-Z])DATV(?![A-Z])",
}


def normalize_label(label: str) -> dict[str, Any]:
    """
    Normalize one raw satellite transmitter mode label.

    Original label is preserved. Multiple modulation,
    protocol and data format matches are allowed.
    """

    if not isinstance(label, str):
        label = "" if label is None else str(label)
    raw_label = label.strip()
    normalized = raw_label.upper().replace("_", " ")

    result = {
        "raw_label": raw_label,
        "missing_label": not bool(raw_label),
        "normalized_label": normalized,
        "modulations": [],
        "protocols": [],
        "data_formats": [],
        "service_types": [],
        "transponder_modes": [],
        "symbol_rates_baud": [],
        "unknown": False,
        "has_signal_type": False,
        "has_rate_only": False,
    }

    for family, pattern in MODULATION_RULES.items():
        if re.search(pattern, normalized):
            result["modulations"].append(family)

    # AO-7 transponder operating modes
    if normalized in ("A", "B C"):
        result["transponder_modes"].append(normalized)

    # Fox satellite Data Under Voice telemetry
    if re.search(r"(?<![A-Z])DUV(?![A-Z])", normalized):
        if "FSK" not in result["modulations"]:
            result["modulations"].append("FSK")

        if 200 not in result["symbol_rates_baud"]:
            result["symbol_rates_baud"].append(200)

    # Satellite voice service labels
    if re.search(r"\bVOICE\b", normalized):
        result["service_types"].append("VOICE")

    for protocol, pattern in PROTOCOL_RULES.items():
        if re.search(pattern, normalized):
            result["protocols"].append(protocol)

    for data_format, pattern in DATA_FORMAT_RULES.items():
        if re.search(pattern, normalized):
            result["data_formats"].append(data_format)

    # Satellite catalogue shorthand:
    # 1k2 = 1200, 2k4 = 2400, 4k8 = 4800, 9k6 = 9600
    shorthand_pattern = r"(?<![A-Z0-9])(\d+)K(\d+)"

    for match in re.finditer(shorthand_pattern, normalized):
        rate = int(match.group(1) + match.group(2)) * (
            10 ** (3 - len(match.group(2)))
        )

        if rate not in result["symbol_rates_baud"]:
            result["symbol_rates_baud"].append(rate)

    # Explicit K/M rates, excluding AX.100 and similar identifiers.
    rate_pattern = r"(?<![A-Z0-9])(\d+(?:\.\d+)?)\s*(K|M)(?![A-Z0-9])"

    for match in re.finditer(rate_pattern, normalized):
        value = float(match.group(1))
        multiplier = match.group(2)

        if multiplier == "K":
            value *= 1000
        elif multiplier == "M":
            value *= 1000000

        rate = int(value)

        if rate not in result["symbol_rates_baud"]:
            result["symbol_rates_baud"].append(rate)
    # Explicit baud notation: 9600 baud, 1200 baud, etc.
    baud_pattern = r"(?<![A-Z0-9])(\d+(?:\.\d+)?)\s*BAUD"
    for match in re.finditer(baud_pattern, normalized):
        rate = int(float(match.group(1)))

        if rate not in result["symbol_rates_baud"]:
            result["symbol_rates_baud"].append(rate)

    result["symbol_rates_baud"].sort()
    result["has_signal_type"] = bool(any([
        result["modulations"],
        result["protocols"],
        result["data_formats"],
        result["service_types"],
        result["transponder_modes"],
    ]))

    result["has_rate_only"] = (
        not result["has_signal_type"]
        and bool(result["symbol_rates_baud"])
    )

    result["unknown"] = (
        not result["missing_label"]
        and not result["has_signal_type"]
    )
    return result


def normalize_modes(modes: list[str]) -> dict[str, Any]:
    """
    Normalize multiple raw mode labels.

    Preserves individual label results and returns
    deduplicated family-level classifications.
    """

    if isinstance(modes, str):
        modes = [modes]

    normalized_labels = [
        normalize_label(mode)
        for mode in modes
    ]

    modulations = set()
    protocols = set()
    data_formats = set()
    service_types = set()
    transponder_modes = set()
    symbol_rates = set()
    unknown_labels = []
    rate_only_labels = []
    fully_unknown_labels = []
    recognized_labels = []
    missing_labels = []

    for item in normalized_labels:
        modulations.update(item["modulations"])
        protocols.update(item["protocols"])
        data_formats.update(item["data_formats"])
        service_types.update(item["service_types"])
        transponder_modes.update(item["transponder_modes"])
        symbol_rates.update(item["symbol_rates_baud"])

        if item["missing_label"]:
            missing_labels.append(item["raw_label"])
        elif item["unknown"]:
            unknown_labels.append(item["raw_label"])

        if item["has_signal_type"]:
            recognized_labels.append(item["raw_label"])

        if item["has_rate_only"]:
            rate_only_labels.append(item["raw_label"])

        if (
            item["unknown"]
            and not item["has_rate_only"]
        ):
            fully_unknown_labels.append(item["raw_label"])

    return {
        "raw_modes": list(modes),
        "normalized_labels": normalized_labels,
        "modulations": sorted(modulations),
        "protocols": sorted(protocols),
        "data_formats": sorted(data_formats),
        "service_types": sorted(service_types),
        "transponder_modes": sorted(transponder_modes),
        "symbol_rates_baud": sorted(symbol_rates),
        "unknown_labels": unknown_labels,
        "missing_labels": missing_labels,
        "missing_label_count": len(missing_labels),
        "rate_only_labels": rate_only_labels,
        "rate_only_count": len(rate_only_labels),
        "fully_unknown_labels": fully_unknown_labels,
        "recognized_labels": recognized_labels,
    }


def classify_mode(label: str) -> list[str]:
    """
    Return all recognized categories for one label.
    """
    result = normalize_label(label)
    return (
        result["modulations"]
        + result["protocols"]
        + result["data_formats"]
        + result["service_types"]
        + result["transponder_modes"]
    )
