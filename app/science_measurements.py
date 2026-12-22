"""Normalize experimental science telemetry without inventing calibration."""

from app.science_calibration import (
    valid_hex,
    measurement,
    valid_number,
    SCHEMA_VERSION,
)

from app.science_provenance import provenance

VERSION = "0.2.1"

SUPPORTED_DECODERS = frozenset({
    "funcube_1",
    "cas9_thermal",
    "erminaz_science",
    "sakhacube_gamma",
})

MAX_FIELDS = 512

SAKHA_TEMPERATURES = {
    "hv_temperature",
    "amp_temperature",
    "sipm_temperature",
    "mcu_temperature",
}


def canonical_unit(decoder, name):
    """Only assign units supported by the instrument parser."""
    if decoder == "funcube_1" and name.endswith("_temperature_c"):
        return "degC"
    if decoder == "erminaz_science" and name == "radiation_counts":
        return "count"
    if decoder == "sakhacube_gamma":
        if name in SAKHA_TEMPERATURES:
            return "degC"
        if name in ("interval_ms", "live_ms", "product_age_ms"):
            return "ms"
        if name in ("baseline_cps", "gamma_count_rate_candidate"):
            return "count/s"
        if name in ("counts", "triggers", "below_threshold", "pileup", "tlm_total_counts") or name in {
                f"band_{i}_counts" for i in range(8)}:
            return "count"
    return None


def normalize(application):
    if not isinstance(application, dict):
        return None

    decoder = application.get("decoder")

    if decoder not in SUPPORTED_DECODERS:
        return None

    fields = application.get("numeric_fields")
    result = []

    quality = application.get(
        "measurement_quality", "unknown"
    )

    if quality not in (
        "unknown",
        "candidate_valid",
        "questionable",
        "invalid",
    ):
        quality = "unknown"

    if decoder == "funcube_1":
        if not isinstance(fields, dict):
            fields = {}

        for name, value in list(fields.items())[:MAX_FIELDS]:
            if not isinstance(name, str):
                continue

            if not valid_number(value):
                continue

            if name.endswith("_temperature_c"):
                result.append(measurement(
                    name,
                    value,
                    category=(
                        "thermal_experiment"
                        if name.startswith(("black_", "silver_"))
                        else "temperature"
                    ),
                    unit="degC",
                    calibration_status="parser_defined",
                    calibration_source="gr-satellites.funcube",
                    quality_status=quality,
                ))

            elif name.startswith("sun_sensor_") and name.endswith("_raw"):
                result.append(measurement(
                    name,
                    value,
                    raw_value=value,
                    category="light",
                    calibration_status="raw",
                    quality_status=quality,
                ))

        # Whole Orbit records are historical instrument samples.
        # Keep their sample identity without inventing measurement epochs.
        packet_type = application.get("packet_type", "")
        records = application.get("records", [])

        thermal_fields = (
            "black_chassis_temperature_c",
            "silver_chassis_temperature_c",
            "black_panel_temperature_c",
            "silver_panel_temperature_c",
            "panel_x_positive_temperature_c",
            "panel_x_negative_temperature_c",
            "panel_y_positive_temperature_c",
            "panel_y_negative_temperature_c",
        )

        if (
            isinstance(packet_type, str)
            and packet_type.startswith("WO")
            and isinstance(records, list)
        ):
            seen = set()

            for record in records[:104]:
                if not isinstance(record, dict):
                    continue

                index = record.get("sample_index")

                if type(index) is not int or not 0 <= index < 104:
                    continue

                if index in seen:
                    continue

                seen.add(index)

                for name in thermal_fields:
                    value = record.get(name)

                    if not valid_number(value):
                        continue

                    item = measurement(
                        name,
                        value,
                        category=(
                            "thermal_experiment"
                            if name.startswith(("black_", "silver_"))
                            else "temperature"
                        ),
                        unit="degC",
                        calibration_status="parser_defined",
                        calibration_source="gr-satellites.funcube",
                        quality_status=quality,
                    )

                    item["sample_index"] = index
                    item["sample_kind"] = "whole_orbit"
                    item["measurement_time_status"] = "unknown"
                    item["sequence_candidate"] = application.get(
                        "sequence_candidate"
                    )

                    result.append(item)

    else:
        if not isinstance(fields, list):
            return None

        lookup = {
            field["name"]: field
            for field in fields[:MAX_FIELDS]
            if isinstance(field, dict)
            and isinstance(field.get("name"), str)
        }

        for field in fields[:MAX_FIELDS]:
            if not isinstance(field, dict):
                continue

            name = field.get("name")
            value = field.get("value")

            if not isinstance(name, str):
                continue

            if not valid_number(value):
                continue

            raw_value = None
            raw_hex = field.get("raw_hex")
            byte_offset = field.get("byte_offset")
            unit = canonical_unit(decoder, name)
            supplied = field.get("unit")
            if supplied is not None and unit is not None and supplied != unit:
                continue
            status = "unverified"
            source = None
            formula = None

            if raw_hex is not None:
                if not valid_hex(raw_hex):
                    continue
            if decoder == "cas9_thermal":
                if name.startswith(
                    "thermoelectric_generator_temperature_"
                ):
                    if raw_hex is not None and (
                            not isinstance(raw_hex, str) or len(raw_hex) != 2
                            or int.from_bytes(bytes.fromhex(raw_hex), "big", signed=True) != value):
                        continue
                    raw_value = value

                elif name.startswith(
                    "thermoelectric_generator_voltage_"
                ):
                    if raw_hex is not None:
                        if not isinstance(raw_hex, str) or len(raw_hex) != 4:
                            continue
                        raw = bytes.fromhex(raw_hex)
                        if len(raw) != 2 or raw[1] > 9 or not math_close(value, raw[0] + raw[1] / 10):
                            continue
                    status = "parser_defined"
                    source = "Kaitai cas9"
                    formula = "byte_0 + byte_1 / 10"

            elif decoder == "erminaz_science":
                if not field.get("derived"):
                    raw_value = value
                    status = "raw"

                elif name == "magnetic_field_magnitude_candidate":
                    formula = "sqrt(x*x + y*y + z*z)"

            elif decoder == "sakhacube_gamma":
                if not field.get("derived"):
                    raw_value = value
                    status = "raw"

                elif name in SAKHA_TEMPERATURES:
                    original = lookup.get(name + "_raw", {})

                    raw_value = original.get("value")
                    raw_hex = original.get("raw_hex")
                    byte_offset = original.get("byte_offset")

                    if (
                        valid_number(raw_value)
                        and math_close(value, raw_value * 0.1)
                    ):
                        status = "parser_defined"
                        source = "Kaitai SbcBeacon"
                        formula = "raw * 0.1"
                    else:
                        continue

                elif name == "gamma_count_rate_candidate":
                    counts = lookup.get("counts", {}).get("value")
                    live = lookup.get("live_ms", {}).get("value")
                    interval = lookup.get("interval_ms", {}).get("value")

                    if not all(
                        valid_number(v)
                        for v in (counts, live, interval)
                    ):
                        continue

                    if (
                        quality != "candidate_valid"
                        or counts < 0
                        or not 0 < live <= interval
                    ):
                        continue

                    if not math_close(value, counts * 1000.0 / live):
                        continue

                    formula = "counts * 1000 / live_ms"

            try:
                item = measurement(
                    name,
                    value,
                    raw_value=raw_value,
                    raw_hex=raw_hex,
                    byte_offset=byte_offset,
                    unit=unit,
                    category=field.get("category"),
                    calibration_status=status,
                    calibration_source=source,
                    calibration_formula=formula,
                    quality_status=quality,
                )
            except ValueError:
                continue

            if "band_active" in field:
                item["band_active"] = bool(
                    field["band_active"]
                )

            if decoder == "sakhacube_gamma":
                item["byte_offset_origin"] = "gamma_body"

            else:
                item["byte_offset_origin"] = "frame"

            result.append(item)

    if not result:
        return None

    decoder_version = application.get("decoder_version", application.get("version"))
    for item in result:
        item["unit_status"] = "parser_defined" if item["unit"] else "unknown"
        origin = provenance(decoder, item, decoder_version)
        if origin is not None:
            item["provenance"] = origin

    return {
        "schema_version": SCHEMA_VERSION,
        "adapter_version": VERSION,
        "decoder": decoder,
        "decoder_version": decoder_version,
        "packet_type": application.get("packet_type"),
        "measurement_count": len(result),
        "science_verified": False,
        "measurement_time_status": application.get(
            "measurement_time_status", "unknown"
        ),
        "measurements": result,
    }


def math_close(a, b):
    import math
    return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def verified_measurement_time(application, received_at):
    """Only explicit UTC instrument epochs with a traceable time reference qualify."""
    from datetime import datetime, timezone
    source = application.get("measurement_time_source")
    if (application.get("measurement_time_status") != "verified"
            or not isinstance(source, str) or not source.strip() or len(source) > 160):
        return None
    try:
        measured = datetime.fromisoformat(application.get("measured_at"))
        received = datetime.fromisoformat(received_at)
        if measured.tzinfo is None or received.tzinfo is None or measured > received:
            return None
        return measured.astimezone(timezone.utc).isoformat()
    except (ValueError, TypeError, OverflowError):
        return None


def attach_science(message):
    """Build internal measurements only from matching decoded instrument frames."""
    meta = dict(message["metadata"])
    meta.pop("science_measurements", None)
    message["metadata"] = meta
    instrument_fields = meta.pop("instrument_fields", {})
    app = meta.get("application_telemetry", {})
    if not isinstance(app, dict) or message.get("decode_status") != "decoded":
        return
    if (app.get("identity_status") == "mismatch"
            or any(meta.get(k) == False for k in ("verified", "crc_valid", "crc_ok"))):
        return
    if not app and isinstance(instrument_fields, dict) and message.get("norad_id"):
        from app.instrument_fields import extract
        fields = {}
        sources = meta.get("telemetry_sources")
        if not isinstance(sources, list):
            return
        for source, values in list(instrument_fields.items())[:2]:
            if not isinstance(source, str) or source not in sources:
                continue
            engine, _, parser = source.partition(".")
            for item in extract(message["norad_id"], engine, parser, values):
                fields.setdefault(item["name"], item)
        if fields:
            items = list(fields.values())[:MAX_FIELDS]
            meta["science_measurements"] = dict(
                schema_version=SCHEMA_VERSION, adapter_version=VERSION,
                measurement_count=len(items), measurements=items, science_verified=False,
                measured_at=None, measurement_time_status="unknown", measurement_time_source=None,
                received_at=message.get("captured_at"))
        return
    owners = {
        "funcube_1": {39444},
        "cas9_thermal": {50466},
        "erminaz_science": {101098, 101095, 101094},
        "sakhacube_gamma": {67290},
    }
    decoder = app.get("decoder")
    if not isinstance(decoder, str) or message.get("norad_id") not in owners.get(decoder, ()):
        return
    try:
        report = normalize(app)
    except (ValueError, TypeError, ArithmeticError):
        # A bad optional instrument field must not discard the received frame.
        return
    if report:
        report["received_at"] = message.get("captured_at")
        measured = verified_measurement_time(app, report["received_at"])
        report["measured_at"] = measured
        report["measurement_time_source"] = app.get("measurement_time_source") if measured else None
        if not measured and report["measurement_time_status"] != "unknown":
            report["measurement_time_status"] = "unverified"
        meta["science_measurements"] = report
