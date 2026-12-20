"""Structured FUNcube-1 telemetry using the installed gr-satellites parser."""

import importlib

VERSION = "0.1.0"

THERMAL_FIELDS = {
    "tempblackchassis": "black_chassis_temperature_c",
    "tempsilverchassis": "silver_chassis_temperature_c",
    "tempblackpanel": "black_panel_temperature_c",
    "tempsilverpanel": "silver_panel_temperature_c",
    "paneltempX+": "panel_x_positive_temperature_c",
    "paneltempX-": "panel_x_negative_temperature_c",
    "paneltempY+": "panel_y_positive_temperature_c",
    "paneltempY-": "panel_y_negative_temperature_c",
}


def parser_module():
    return importlib.import_module(
        "satellites.telemetry.funcube"
    )


def thermal_fields(record):
    return {
        target: round(float(record[source]), 4)
        for source, target in THERMAL_FIELDS.items()
        if source in record
    }


def parse(payload):
    if len(payload) != 256:
        return None

    # Accept only FUNcube-1 flight model and known frame types.
    if payload[0] >> 6 != 2 or payload[0] & 63 > 23:
        return None

    module = parser_module()
    frame = module.Frame.parse(payload)

    if str(frame.header.satid) != "FC1FM":
        return None

    kind = str(frame.header.frametype)

    result = {
        "decoder": "funcube_1",
        "decoder_version": VERSION,
        "interpretation_status": "experimental",
        "application_bytes": len(payload),
        "packet_type": kind,
        "sequence_candidate": int(frame.realtime.sw.seqnumber),
        "science_payload_verified": False,
        "calibration_source": "gr-satellites.funcube",
    }

    realtime = thermal_fields(frame.realtime.bob)

    for index, value in enumerate(frame.realtime.bob.sunsensor):
        realtime[f"sun_sensor_{index}_raw"] = int(value)

    result["numeric_fields"] = realtime

    if kind.startswith("WO"):
        chunk = int(kind[2:])

        if not 1 <= chunk <= 12:
            return None

        start = (chunk - 1) * 200
        end = min(start + 200, 2392)

        records = []

        # Decode only complete 23-byte records.
        # Never interpret a partial record or the trailing callsign.
        first_record = (start + 22) // 23

        for index in range(first_record, 104):
            absolute = index * 23

            if absolute + 23 > end:
                break

            offset = absolute - start

            record = module.WholeOrbitFC1.parse(
                frame.payload[offset:offset + 23]
            )

            records.append({
                "sample_index": index,
                **thermal_fields(record),
                "photovoltage_raw": list(record.photovoltage),
                "photocurrent_raw": int(record.photocurrent),
                "batteryvoltage_raw": int(record.batteryvoltage),
                "systemcurrent_raw": int(record.systemcurrent),
            })

        result.update(
            chunk_index=chunk,
            record_count=len(records),
            records=records,
            measurement_time_status="unknown",
        )

    elif kind.startswith("HR"):
        records = []

        for index, record in enumerate(frame.payload):
            records.append({
                "sample_index": index,
                "sun_sensor_raw": list(record.sunsensor),
                "photocurrent_raw": int(record.photocurrent),
                "batteryvoltage_raw": int(record.batteryvoltage),
            })

        result.update(
            record_count=len(records),
            records=records,
            measurement_time_status="unknown",
        )

    elif kind.startswith("FM"):
        text = bytes(frame.payload).rstrip(b"\x00 ")

        if (
            len(text) >= 4
            and all(32 <= value <= 126 for value in text)
            and any(
                65 <= value <= 90 or 97 <= value <= 122
                for value in text
            )
        ):
            result["decoded_text"] = text.decode("ascii")
            result["interpretation_status"] = "text_decoded"

    return result


class WholeOrbitAssembler:
    """Bounded reassembly of FUNcube-1 Whole Orbit records."""

    def __init__(self):
        self.sequence = None
        self.chunks = {}
        self.conflicted = False

    def add(self, payload):
        if len(payload) != 256:
            return False

        if payload[0] >> 6 != 2:
            return False

        if payload[0] & 63 >= 12:
            return False

        frame = parser_module().Frame.parse(payload)

        sequence = int(frame.realtime.sw.seqnumber)
        chunk = int(str(frame.header.frametype)[2:])

        if self.sequence is None:
            self.sequence = sequence

        if sequence != self.sequence:
            return False

        data = bytes(frame.payload)

        if chunk in self.chunks:
            if self.chunks[chunk] != data:
                self.conflicted = True
                return False
            return not self.conflicted

        if self.conflicted:
            return False

        self.chunks[chunk] = data
        return True

    def result(self):
        if self.conflicted:
            return None

        module = parser_module()

        records = []
        recovered = 0

        for index in range(104):
            start = index * 23
            end = start + 23

            first = start // 200 + 1
            last = (end - 1) // 200 + 1

            if not all(
                n in self.chunks
                for n in range(first, last + 1)
            ):
                continue

            data = b"".join(
                self.chunks[n]
                for n in range(first, last + 1)
            )

            offset = start - (first - 1) * 200

            record = module.WholeOrbitFC1.parse(
                data[offset:offset + 23]
            )

            records.append({
                "sample_index": index,
                **thermal_fields(record),
                "photovoltage_raw": list(record.photovoltage),
                "photocurrent_raw": int(record.photocurrent),
                "batteryvoltage_raw": int(record.batteryvoltage),
                "systemcurrent_raw": int(record.systemcurrent),
            })

            if first != last:
                recovered += 1

        return {
            "decoder": "funcube_1",
            "decoder_version": VERSION,
            "packet_type": "WO-ASSEMBLED",
            "sequence_candidate": self.sequence,
            "chunk_count": len(self.chunks),
            "expected_chunks": 12,
            "record_count": len(records),
            "expected_records": 104,
            "recovered_cross_frame_records": recovered,
            "complete": len(records) == 104,
            "records": records,
            "measurement_time_status": "unknown",
            "interpretation_status": "experimental",
            "science_payload_verified": False,
            "calibration_source": "gr-satellites.funcube",
        }
