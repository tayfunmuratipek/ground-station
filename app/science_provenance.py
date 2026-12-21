"""Versioned provenance for experimental scientific measurements."""

VERSION = "0.1.0"

RULES = {
    "funcube_temperature": {
        "source": "gr-satellites.funcube",
        "method": "parser_conversion",
        "formula": None,
        "evidence": "parser_defined",
    },
    "funcube_sun_sensor": {
        "source": "gr-satellites.funcube",
        "method": "raw_extraction",
        "formula": None,
        "evidence": "parser_defined",
    },
    "cas9_voltage": {
        "source": "Kaitai cas9",
        "method": "parser_conversion",
        "formula": "byte_0 + byte_1 / 10",
        "evidence": "parser_defined",
    },
    "cas9_temperature": {
        "source": "Kaitai cas9",
        "method": "signed_integer_extraction",
        "formula": None,
        "evidence": "parser_defined",
    },
    "erminaz_raw": {
        "source": "Kaitai erminaz2 / CCSDS APID 400",
        "method": "raw_extraction",
        "formula": None,
        "evidence": "parser_defined",
    },
    "erminaz_magnitude": {
        "source": "Ground Station",
        "method": "mathematical_derivation",
        "formula": "sqrt(x*x + y*y + z*z)",
        "evidence": "experimental",
    },
    "sakha_raw": {
        "source": "Kaitai sakhacubecholbon.SbcBeacon",
        "method": "raw_extraction",
        "formula": None,
        "evidence": "parser_defined",
    },
    "sakha_temperature": {
        "source": "Kaitai sakhacubecholbon.SbcBeacon",
        "method": "parser_conversion",
        "formula": "raw * 0.1",
        "evidence": "parser_defined",
    },
    "sakha_count_rate": {
        "source": "Ground Station",
        "method": "mathematical_derivation",
        "formula": "counts * 1000 / live_ms",
        "evidence": "experimental",
    },
}


def rule_id(decoder, field):
    name = field.get("name", "")
    status = field.get("calibration_status")

    if not isinstance(name, str):
        return None

    if decoder == "funcube_1":
        if (
            name.endswith("_temperature_c")
            and status == "parser_defined"
        ):
            return "funcube_temperature"

        if (
            name.startswith("sun_sensor_")
            and name.endswith("_raw")
            and status == "raw"
        ):
            return "funcube_sun_sensor"

    elif decoder == "cas9_thermal":
        if (
            name.startswith("thermoelectric_generator_voltage_")
            and status == "parser_defined"
        ):
            return "cas9_voltage"

        if name.startswith(
            "thermoelectric_generator_temperature_"
        ):
            return "cas9_temperature"

    elif decoder == "erminaz_science":
        if name == "magnetic_field_magnitude_candidate":
            return "erminaz_magnitude"

        if status == "raw":
            return "erminaz_raw"

    elif decoder == "sakhacube_gamma":
        if name == "gamma_count_rate_candidate":
            return "sakha_count_rate"

        if name in {
            "hv_temperature",
            "amp_temperature",
            "sipm_temperature",
            "mcu_temperature",
        } and status == "parser_defined":
            return "sakha_temperature"

        if status == "raw":
            return "sakha_raw"

    return None


def provenance(decoder, field, decoder_version=None):
    if not isinstance(field, dict):
        return None

    identifier = rule_id(decoder, field)

    if identifier is None:
        return None

    rule = RULES[identifier]

    return {
        "rule_id": identifier,
        "rule_version": VERSION,
        "decoder": decoder,
        "decoder_version": decoder_version,
        "source": rule["source"],
        "method": rule["method"],
        "formula": rule["formula"],
        "evidence": rule["evidence"],
        "independently_validated": False,
        "physical_calibration_verified": False,
        "real_rf_validated": False,
    }
