"""Experimental ERMINAZ-2 scientific sensor telemetry decoder."""

import math
import struct

VERSION = "0.1.0"

NORAD_IDS = frozenset({
    101098,
    101095,
    101094,
})

FRAME_SIZE = 223
SENSOR_APID = 400
SENSOR_PAYLOAD_SIZE = 130
FILL_MARKER = 0xDEADBEAF


def parse(data):
    if not isinstance(data, bytes):
        return None

    if len(data) != FRAME_SIZE:
        return None

    channel_id, master_count, virtual_count, status = (
        struct.unpack_from(">HBBH", data, 0)
    )

    if channel_id >> 14 != 0:
        return None

    if channel_id & 1 != 1:
        return None

    if status != 0x1800:
        return None

    packet_id, sequence, packet_length = (
        struct.unpack_from(">HHH", data, 6)
    )

    if packet_id >> 12 != 0:
        return None

    if packet_id & 0x7FF != SENSOR_APID:
        return None

    if packet_length + 1 != SENSOR_PAYLOAD_SIZE:
        return None

    if struct.unpack_from(">I", data, 16)[0] == FILL_MARKER:
        return None

    fields = []

    def add(name, value, offset, size, category, unit=None):
        if isinstance(value, float) and not math.isfinite(value):
            return

        fields.append({
            "name": name,
            "value": value,
            "unit": unit,
            "category": category,
            "byte_offset": offset,
            "raw_hex": data[offset:offset + size].hex().upper(),
            "calibration_status": "unverified",
        })

    def read(name, fmt, offset, category, unit=None):
        value = struct.unpack_from(fmt, data, offset)[0]
        add(name, value, offset, struct.calcsize(fmt), category, unit)
        return value

    def vector(prefix, fmt, offset, category):
        size = struct.calcsize(fmt)
        return [
            read(
                prefix + "_" + axis,
                fmt,
                offset + index * size,
                category,
            )
            for index, axis in enumerate(("x", "y", "z"))
        ]

    read("sensor_timestamp_raw", ">Q", 12, "timing")

    read("radiation_timestamp_raw", ">I", 20, "timing")
    read("radiation_integration_time_raw", ">I", 24, "radiation")
    read("radiation_counts", ">H", 28, "radiation", "count")

    read("radiation_doserate_raw", ">f", 30, "radiation")

    read("sensor_temperature_raw", ">f", 34, "temperature")

    for index, name in enumerate(
        ("real", "i", "j", "k", "estimated_accuracy")
    ):
        read("rotation_" + name, ">f", 38 + index * 4, "orientation")

    magnetic = vector("magnetic_field", ">f", 58, "magnetic_field")

    vector("magnetic_field_raw", ">h", 70, "magnetic_field")

    read("magnetic_timestamp_raw", ">I", 76, "timing")

    vector("angular_velocity", ">f", 80, "angular_velocity")

    for index, name in enumerate(("real", "i", "j", "k")):
        read(
            "angular_velocity_quaternion_" + name,
            ">f",
            92 + index * 4,
            "angular_velocity",
        )

    vector("angular_velocity_raw", ">h", 108, "angular_velocity")

    read("angular_velocity_temperature_raw", ">h", 114, "temperature")
    read("angular_velocity_timestamp_raw", ">I", 116, "timing")

    vector("acceleration", ">f", 120, "acceleration")
    vector("acceleration_raw", ">h", 132, "acceleration")

    read("acceleration_timestamp_raw", ">I", 138, "timing")

    derived = []

    if all(math.isfinite(value) for value in magnetic):
        derived.append({
            "name": "magnetic_field_magnitude_candidate",
            "value": math.hypot(*magnetic),
            "unit": None,
            "category": "magnetic_field",
            "calibration_status": "unverified",
            "derived": True,
        })

    return {
        "decoder": "erminaz_science",
        "version": VERSION,
        "interpretation_status": "experimental",
        "packet_type": "CCSDS_APID_400",
        "application_bytes": SENSOR_PAYLOAD_SIZE,
        "science_payload_verified": False,
        "measurement_time_status": "unverified",
        "calibration_status": "unverified",
        "spacecraft_id": (channel_id >> 4) & 0x3FF,
        "virtual_channel_id": (channel_id >> 1) & 7,
        "master_channel_frame_count": master_count,
        "virtual_channel_frame_count": virtual_count,
        "sequence_candidate": sequence & 0x3FFF,
        "numeric_fields": fields + derived,
    }
