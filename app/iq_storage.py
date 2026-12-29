
import hashlib
from collections import OrderedDict
from threading import RLock
import json
import os
import shutil
import uuid

from datetime import datetime, timezone
from pathlib import Path

from app.storage_volume import StorageVolume


class IQStorageError(RuntimeError):
    """Raised when IQ storage operations cannot be completed."""


class IQStorage:
    """
    Manages raw IQ recordings and their metadata.

    The storage layer is independent of SDR hardware.
    Incoming IQ data must already be encoded in the selected
    raw sample format.
    """

    def __init__(
        self,
        base_dir="/var/lib/ground-station/raw",
        max_storage_bytes=70 * 1024**3,
        min_free_bytes=15 * 1024**3,
        chunk_size=4 * 1024 * 1024,
        *,
        volume=None,
    ):
        self.base_dir = Path(base_dir)
        self.max_storage_bytes = int(max_storage_bytes)
        self.min_free_bytes = int(min_free_bytes)
        self.chunk_size = int(chunk_size)

        if self.max_storage_bytes <= 0:
            raise ValueError("max_storage_bytes must be positive")

        if self.min_free_bytes < 0:
            raise ValueError("min_free_bytes cannot be negative")

        if self.chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        self.volume = volume or StorageVolume()
        self.volume.prepare(self.base_dir)
        self._checksum_cache = OrderedDict()
        self._checksum_cache_lock = RLock()
        self._checksum_cache_limit = 128

    @staticmethod
    def _utc_datetime(value=None):
        if value is None:
            value = datetime.now(timezone.utc)

        if isinstance(value, str):
            value = datetime.fromisoformat(value)

        if not isinstance(value, datetime):
            raise TypeError("Timestamp must be a datetime or ISO string")

        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)

        return value.astimezone(timezone.utc)

    @staticmethod
    def _safe_satellite_name(value):
        value = str(value or "UNKNOWN").strip()
        safe = "".join(
            character if character.isalnum() or character in "-_"
            else "_"
            for character in value
        )
        return safe[:80] or "UNKNOWN"

    @staticmethod
    def _validate_metadata(metadata):
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dictionary")

        required = (
            "norad_id",
            "satellite_name",
            "center_frequency_hz",
            "sample_rate_hz",
            "sample_format",
            "device_name",
        )

        missing = [
            field for field in required
            if metadata.get(field) is None
        ]

        if missing:
            raise ValueError(
                f"Missing required metadata fields: {missing}"
            )

        norad_id = int(metadata["norad_id"])
        frequency = float(metadata["center_frequency_hz"])
        sample_rate = int(metadata["sample_rate_hz"])

        if norad_id <= 0:
            raise ValueError("norad_id must be positive")

        if frequency <= 0:
            raise ValueError("center_frequency_hz must be positive")

        if sample_rate <= 0:
            raise ValueError("sample_rate_hz must be positive")

        return {
            **metadata,
            "norad_id": norad_id,
            "satellite_name": str(metadata["satellite_name"]),
            "center_frequency_hz": frequency,
            "sample_rate_hz": sample_rate,
        }

    @staticmethod
    def _validate_sample_size(sample_format, file_size):
        if file_size <= 0:
            raise IQStorageError("IQ recording contains no samples")
        if sample_format == "ci8_interleaved" and file_size % 2:
            raise IQStorageError("CI8 recording ends with an incomplete I/Q pair")

    def _completed_storage_bytes(self, exclude_path=None):
        total = 0

        if not self.base_dir.exists():
            return total

        excluded = (
            Path(exclude_path)
            if exclude_path is not None
            else None
        )

        for pattern in ("*.iq", "*.iq.partial"):
            for path in self.base_dir.rglob(pattern):
                try:
                    if path == excluded:
                        continue

                    if path.is_file():
                        total += path.stat().st_size
                except OSError:
                    continue

        return total

    def get_storage_status(self, exclude_path=None):
        self.volume.check(self.base_dir)
        usage = shutil.disk_usage(self.base_dir)

        return {
            "base_dir": str(self.base_dir),
            "total_bytes": usage.total,
            "used_bytes": usage.used,
            "free_bytes": usage.free,
            "recordings_bytes": self._completed_storage_bytes(
                exclude_path=exclude_path,
            ),
            "max_storage_bytes": self.max_storage_bytes,
            "min_free_bytes": self.min_free_bytes,
        }

    def _check_storage_capacity(self, expected_bytes, existing_bytes, in_progress_bytes=0):
        self.volume.check(self.base_dir)
        if existing_bytes + in_progress_bytes + expected_bytes > self.max_storage_bytes:
            raise IQStorageError("IQ recording storage budget would be exceeded")
        if shutil.disk_usage(self.base_dir).free - expected_bytes < self.min_free_bytes:
            raise IQStorageError("Insufficient free disk space for IQ recording")

    def _recording_directory(self, metadata, started_at):
        date_path = started_at.strftime("%Y/%m/%d")
        satellite_name = self._safe_satellite_name(
            metadata["satellite_name"]
        )
        satellite_dir = (
            self.base_dir
            / date_path
            / f'{metadata["norad_id"]}_{satellite_name}'
        )

        # Record a canonical path so the stored identity also survives a
        # platform alias such as macOS /var -> /private/var.
        return self.volume.prepare(satellite_dir).resolve()

    def write_recording(self, iq_data, metadata, started_at=None, recording_id=None):
        """Write and verify one complete IQ recording under the volume lock."""
        with self.volume.lock(self.base_dir) as device:
            return self._write_recording(iq_data, metadata, started_at, recording_id, device)

    def check_recording_capacity(self, expected_bytes):
        """Check room for the planned capture before starting its source."""
        with self.volume.lock(self.base_dir):
            self._check_storage_capacity(expected_bytes, self._completed_storage_bytes())

    def _write_recording(self, iq_data, metadata, started_at, recording_id, device):
        metadata = self._validate_metadata(metadata)
        started_at = self._utc_datetime(started_at)

        recording_id = str(recording_id or uuid.uuid4().hex)

        if not recording_id or any(
            character not in "abcdefghijklmnopqrstuvwxyz"
            "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
            for character in recording_id
        ):
            raise ValueError("Invalid recording_id")

        directory = self._recording_directory(
            metadata,
            started_at,
        )

        stem = f"capture_{recording_id}"

        final_iq_path = directory / f"{stem}.iq"
        partial_iq_path = directory / f"{stem}.iq.partial"
        final_metadata_path = directory / f"{stem}.json"
        partial_metadata_path = directory / f"{stem}.json.partial"
        recovery_manifest_path = directory / f"{stem}.recovery.json"

        paths = (
            final_iq_path,
            partial_iq_path,
            final_metadata_path,
            partial_metadata_path,
            recovery_manifest_path,
        )

        if any(path.exists() for path in paths):
            raise IQStorageError(
                f"Recording already exists: {recording_id}"
            )

        digest = hashlib.sha256()
        file_size = 0

        existing_bytes = self._completed_storage_bytes()
        expected_bytes = memoryview(iq_data).nbytes if isinstance(
            iq_data, (bytes, bytearray, memoryview),
        ) else 0
        self._check_storage_capacity(expected_bytes, existing_bytes)

        from app.iq_recovery_manifest import write_manifest

        write_manifest(
            recovery_manifest_path,
            recording_id,
            metadata,
            started_at,
        )

        try:
            with partial_iq_path.open("xb") as output:
                if device is not None and os.fstat(output.fileno()).st_dev != device:
                    raise IQStorageError("IQ output no longer points to the configured volume")
                if isinstance(
                    iq_data,
                    (bytes, bytearray, memoryview),
                ):
                    chunks = (
                        memoryview(iq_data)[
                            offset:offset + self.chunk_size
                        ]
                        for offset in range(
                            0,
                            len(iq_data),
                            self.chunk_size,
                        )
                    )
                else:
                    chunks = iter(iq_data)

                for chunk in chunks:
                    if not isinstance(
                        chunk,
                        (bytes, bytearray, memoryview),
                    ):
                        raise TypeError(
                            "IQ chunks must be bytes-like objects"
                        )

                    if not chunk:
                        continue

                    chunk = memoryview(chunk)

                    self._check_storage_capacity(len(chunk), existing_bytes, file_size)

                    output.write(chunk)
                    # Do not leave an accepted SDR block in Python buffering on process exit.
                    output.flush()
                    digest.update(chunk)
                    file_size += len(chunk)

                self._validate_sample_size(metadata["sample_format"], file_size)

                output.flush()
                os.fsync(output.fileno())
            completed_at = datetime.now(timezone.utc)

            recording_metadata = {
                **metadata,
                "recording_id": recording_id,
                "started_at": started_at.isoformat(),
                "completed_at": completed_at.isoformat(),
                "file_format": "raw_binary",
                "file_path": str(final_iq_path),
                "file_size_bytes": file_size,
                "sha256": digest.hexdigest(),
            }

            self.volume.check(directory)
            with partial_metadata_path.open(
                "x",
                encoding="utf-8",
            ) as output:
                if device is not None and os.fstat(output.fileno()).st_dev != device:
                    raise IQStorageError("IQ metadata no longer points to the configured volume")
                json.dump(
                    recording_metadata,
                    output,
                    indent=2,
                    sort_keys=True,
                )
                output.write("\n")
                output.flush()
                os.fsync(output.fileno())

            os.replace(partial_iq_path, final_iq_path)

            try:
                os.replace(
                    partial_metadata_path,
                    final_metadata_path,
                )
            except Exception:
                # Preserve captured samples if metadata finalization fails.
                # The recovery manifest retains the original RF context.
                try:
                    if final_iq_path.exists() and not partial_iq_path.exists():
                        os.rename(final_iq_path, partial_iq_path)
                except OSError:
                    # Preserve the final IQ file in place if rollback fails.
                    # Never delete captured samples during error recovery.
                    pass
                raise

            recording = {
                "recording_id": recording_id,
                "iq_file_path": str(final_iq_path),
                "metadata_file_path": str(final_metadata_path),
                "file_size_bytes": file_size,
                "sha256": digest.hexdigest(),
                "metadata": recording_metadata,
            }

            try:
                directory_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory_fd)
                finally:
                    os.close(directory_fd)
            except OSError as exc:
                error = IQStorageError("Could not sync the IQ recording directory")
                error.recording = recording
                raise error from exc

            return recording

        except Exception:
            # Partial files are intentionally preserved for inspection.
            raise

    @staticmethod
    def _file_identity(stat):
        return (
            stat.st_dev,
            stat.st_ino,
            stat.st_size,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
        )

    def _verify_recording_checksum(self, iq_path, expected_sha256):
        try:
            with iq_path.open("rb") as source:
                identity = self._file_identity(
                    os.fstat(source.fileno())
                )

                key = (
                    str(iq_path),
                    identity,
                    expected_sha256,
                )

                with self._checksum_cache_lock:
                    cached = key in self._checksum_cache
                    if cached:
                        self._checksum_cache.move_to_end(key)

                if not cached:
                    hasher = hashlib.sha256()

                    while True:
                        chunk = source.read(self.chunk_size)
                        if not chunk:
                            break
                        hasher.update(chunk)

                    if hasher.hexdigest() != expected_sha256:
                        raise IQStorageError(
                            "Recording SHA-256 checksum does not match metadata"
                        )

                if (
                    self._file_identity(os.fstat(source.fileno()))
                    != identity
                    or self._file_identity(iq_path.stat())
                    != identity
                ):
                    raise IQStorageError(
                        "IQ recording changed during verification"
                    )

                if not cached:
                    with self._checksum_cache_lock:
                        self._checksum_cache[key] = True
                        self._checksum_cache.move_to_end(key)

                        while (
                            len(self._checksum_cache)
                            > self._checksum_cache_limit
                        ):
                            self._checksum_cache.popitem(last=False)

        except OSError as exc:
            raise IQStorageError(
                f"Unable to verify recording checksum: {exc}"
            ) from exc

    def read_recording(self, iq_file_path):
        """
        Load and validate metadata for a completed IQ recording.
        """
        iq_path = Path(iq_file_path).resolve()
        self.volume.check(iq_path)

        try:
            iq_path.relative_to(self.base_dir.resolve())
        except ValueError:
            raise IQStorageError(
                "Recording is outside the configured storage directory"
            )

        if iq_path.suffix != ".iq" or not iq_path.is_file():
            raise IQStorageError(
                "Completed IQ recording does not exist"
            )

        metadata_path = iq_path.with_suffix(".json")

        if not metadata_path.is_file():
            raise IQStorageError(
                "Recording metadata file does not exist"
            )

        try:
            with metadata_path.open("r", encoding="utf-8") as source:
                metadata = json.load(source)
        except (OSError, json.JSONDecodeError) as exc:
            raise IQStorageError(
                f"Unable to read recording metadata: {exc}"
            ) from exc

        if not isinstance(metadata, dict):
            raise IQStorageError(
                "Recording metadata must be a dictionary"
            )

        recorded_path = metadata.get("file_path")
        if (
            not isinstance(recorded_path, str)
            or not Path(recorded_path).is_absolute()
            or Path(recorded_path).resolve() != iq_path
        ):
            raise IQStorageError(
                "Recording metadata file path does not match"
            )

        actual_size = iq_path.stat().st_size

        self._validate_sample_size(metadata.get("sample_format"), actual_size)

        if metadata.get("file_size_bytes") != actual_size:
            raise IQStorageError(
                "Recording file size does not match metadata"
            )

        expected_sha256 = metadata.get("sha256")

        if (
            not isinstance(expected_sha256, str)
            or len(expected_sha256) != 64
        ):
            raise IQStorageError(
                "Recording SHA-256 metadata is missing or invalid"
            )

        self._verify_recording_checksum(
            iq_path, expected_sha256
        )

        return {
            "iq_file_path": str(iq_path),
            "metadata_file_path": str(metadata_path),
            "file_size_bytes": actual_size,
            "sha256": metadata.get("sha256"),
            "metadata": metadata,
        }

    def read_recording_chunks(
        self,
        iq_file_path,
        chunk_size=None,
    ):
        """
        Read a completed IQ recording incrementally.

        Memory usage is bounded by chunk_size.
        """
        recording = self.read_recording(iq_file_path)

        if chunk_size is None:
            chunk_size = self.chunk_size

        chunk_size = int(chunk_size)

        if chunk_size <= 0:
            raise ValueError("chunk_size must be positive")

        iq_path = Path(recording["iq_file_path"])

        with iq_path.open("rb") as source:
            while True:
                chunk = source.read(chunk_size)

                if not chunk:
                    break

                yield chunk
