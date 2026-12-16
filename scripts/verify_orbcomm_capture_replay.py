"""Verify the known ORBCOMM station capture through a disposable publication queue."""
import argparse
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile

from app import database
from app.capture_pipeline import CapturePipeline
from app.capture_segment_manager import CaptureSegmentManager
from app.decoder_pipeline import DecoderPipeline
from app.decoder_registry import DecoderRegistry
from app.iq_storage import IQStorage
from app.orbcomm_decoder import register_orbcomm_decoder
from app.public_export import write_json
from app.public_publish import PublicationQueue, merge_batch
from app.validate_public_archive import verify_public_archive


class ReplaySource:
    def __init__(self, path):
        self.path = path

    def get_metadata(self):
        return {
            "norad_id": 41189, "satellite_name": "ORBCOMM FM116",
            "center_frequency_hz": 137800000, "sample_rate_hz": 50000,
            "sample_format": "ci8_interleaved", "device_name": "ORBCOMM IQ replay",
            "source_type": "test_replay",
        }

    def read_chunks(self, duration_seconds):
        with self.path.open("rb") as stream:
            yield from iter(lambda: stream.read(65536), b"")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("iq", type=Path)
    args = parser.parse_args()
    if args.iq.stat().st_size != 4_800_000:
        parser.error("Expected the 48-second Doppler-corrected station recording.")
    with tempfile.TemporaryDirectory(prefix="orbcomm-replay-") as directory:
        root = Path(directory).resolve()
        db = root / "replay.db"
        database.configure_database(db)
        database.initialize_database()
        queue = PublicationQueue(db)
        queue.enroll_new()
        registry = DecoderRegistry()
        register_orbcomm_decoder(registry, doppler_at=lambda *_: {"doppler_shift_hz": 0.0})
        storage = IQStorage(base_dir=root / "iq", min_free_bytes=0)
        pipeline = CapturePipeline(
            segment_manager=CaptureSegmentManager(), iq_storage=storage,
            decoder_pipeline=DecoderPipeline(registry=registry, iq_storage=storage),
            source_factory=ReplaySource,
        )
        now = datetime.now(timezone.utc)
        database.create_capture_session({
            "start_at": now, "end_at": now + timedelta(seconds=48),
            "center_frequency_hz": 137800000, "low_hz": 137775000,
            "high_hz": 137825000, "bandwidth_hz": 50000,
            # Exercise the live-only filter inside a disposable database.
            "capture_mode": "live",
        }, "orbcomm-replay")
        replay = pipeline.capture_segment(
            "orbcomm-replay", duration_seconds=48, source_options={"path": args.iq},
            session_metadata={"transmitters": [{
                "norad_id": 41189, "satellite_name": "ORBCOMM FM116", "frequency_type": "exact",
                "low_hz": 137800000, "high_hz": 137800000, "mode": "FM",
            }]},
        )
        print("Decode results:", replay["decoding"])
        if len(replay["decoding"]) != 1 or replay["decoding"][0]["status"] != "decoded":
            raise SystemExit("ORBCOMM dispatch or decode failed.")
        queue.enroll_new()
        batch = queue.next_batch(0)
        messages = queue.messages(batch["id"]) if batch else []
        if len(messages) != 2:
            raise SystemExit(f"Expected two public ephemeris records, got {len(messages)}.")
        telemetry = [message["telemetry"] for message in messages]
        if any("gps_week" in fields for fields in telemetry):
            raise SystemExit("The public field allowlist unexpectedly includes GPS timing fields.")
        if abs(telemetry[0]["altitude_km"] - 694.74) > .02:
            raise SystemExit("Unexpected decoded altitude.")
        for message in messages:
            if "payload_hex" in message or "raw_file_path" in message:
                raise SystemExit("Private fields reached the public queue.")
            print("Public message:", message["decoded_message"])
        public = root / "site"
        (public / "messages").mkdir(parents=True)
        write_json(public / "messages" / "index.json", {"schema_version": 2, "pages": []})
        write_json(public / "latest.json", {"schema_version": 1, "total_messages": 0, "messages": []})
        merge_batch(public, batch["id"], messages)
        if verify_public_archive(public) != (1, 2, 0):
            raise SystemExit("Public archive verification failed.")
        print("OK: 2 readable telemetry messages, 2 public queue entries, valid archive")


if __name__ == "__main__":
    main()
