"""Experimental, explicitly labelled sensor fields from local telemetry parsers."""
from app.science_calibration import measurement
from app.telemetry_fields import allowed

# Match the entire leaf, including its unit. Housekeeping (PATE current,
# X-ray sun pointing, EUV enable flags) never qualifies as a sensor reading.
FIELDS = {
    "solar_uv_irradiance_w_m2": ("solar_uv", "W/m²"),
    "solar_euv_irradiance_w_m2": ("solar_euv", "W/m²"),
    "solar_xray_flux_w_m2": ("solar_xray", "W/m²"),
    "solar_x_ray_flux_w_m2": ("solar_xray", "W/m²"),
    "electron_density_m3": ("ionosphere", "m⁻³"),
    "ion_density_m3": ("ionosphere", "m⁻³"),
    "plasma_temperature_k": ("plasma", "K"),
    "electron_temperature_k": ("plasma", "K"),
    "energetic_particle_counts": ("energetic_particles", "count"),
    "proton_counts": ("energetic_particles", "count"),
    "electron_counts": ("energetic_particles", "count"),
}


def extract(norad, engine, parser, values):
    if engine not in ("gr", "kaitai") or not parser or not isinstance(values, dict):
        return []
    fields = []
    for path, value in list(values.items())[:512]:
        if type(value) not in (int, float) or not allowed(path, value):
            continue
        key = path.split(".")[-1].lower()
        if (norad == 66778 and engine == "kaitai" and parser == "foresail1p"
                and key in {f"magnetometer_measurement_{axis}" for axis in "xyz"}):
            if type(value) is not int or not -32768 <= value <= 32767:
                continue
            field = measurement(path, value, raw_value=value, category="magnetic_field",
                                calibration_status="raw", calibration_source="kaitai.foresail1p")
        elif key in FIELDS:
            category, unit = FIELDS[key]
            if value < 0 or (unit == "count" and type(value) is not int):
                continue
            field = measurement(path, value, category=category, unit=unit,
                                calibration_status="parser_defined",
                                calibration_source=f"{engine}.{parser}")
        else:
            continue
        field["unit_status"] = "parser_defined" if field["unit"] else "unknown"
        field["provenance"] = dict(
            rule_id=key, rule_version="1", decoder=parser, decoder_version=None,
            source=f"{engine}.{parser}", method="raw_extraction" if field["raw_value"] is not None
            else "parser_conversion", formula=None, evidence="parser_defined",
            independently_validated=False, physical_calibration_verified=False,
            real_rf_validated=False)
        fields.append(field)
    return fields
