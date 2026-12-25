from collections import Counter
from datetime import datetime, timezone
from typing import Any
from app.iq_storage import IQStorage
from app.database import save_message
from app import database
from app.decoder_registry import DecoderRegistry
from app.message_archive import MessageValidationError, normalize_message
import hashlib
import json
import threading
from app.signal_identity import build_signal_key

class DecoderPipelineError(RuntimeError):
    """Raised when the decoder pipeline cannot process an input."""


class DecoderPipeline:
    """
    Routes IQ data to compatible decoders and archives their outputs.

    This pipeline is hardware-independent. It does not communicate
    with SDR devices or implement any radio protocol itself.
    """

    def __init__(
        self,
        registry: DecoderRegistry,
        message_saver=None,
        iq_storage=None,
    ):
        if not isinstance(registry, DecoderRegistry):
            raise TypeError("registry must be a DecoderRegistry")

        if iq_storage is not None and not isinstance(iq_storage, IQStorage):
            raise TypeError("iq_storage must be an IQStorage instance")

        self.registry = registry
        self.message_saver = message_saver or save_message
        self.iq_storage = iq_storage
        self._decoder_lock = threading.Lock()

    @staticmethod
    def _normalize_context(context):
        if not isinstance(context, dict):
            raise TypeError("context must be a dictionary")

        required = (
            "norad_id",
            "satellite_name",
            "frequency_hz",
            "modulation",
            "protocol",
        )

        missing = [
            field for field in required
            if context.get(field) is None
        ]

        if missing:
            raise ValueError(
                f"Missing decoder context fields: {missing}"
            )

        norad_id = int(context["norad_id"])
        frequency = float(context["frequency_hz"])

        if norad_id <= 0:
            raise ValueError("norad_id must be positive")

        if frequency <= 0:
            raise ValueError("frequency_hz must be positive")

        return {
            **context,
            "norad_id": norad_id,
            "satellite_name": str(context["satellite_name"]),
            "frequency_hz": frequency,
            "modulation": str(context["modulation"]).upper(),
            "protocol": str(context["protocol"]).upper(),
        }

    @staticmethod
    def _decoder_metadata(definition):
        return {
            "decoder_name": definition.name,
            "decoder_description": definition.description,
            "decoder_metadata": definition.metadata,
        }

    @staticmethod
    def _message_identity(
        context,
        definition,
        data_formats=None,
        symbol_rate=None,
    ):
        segment_id = context.get("capture_segment_id")

        if segment_id is None:
            return None

        return [
            context.get("capture_session_key"),
            segment_id,
            context["norad_id"],
            build_signal_key(
                context,
                data_formats=data_formats,
                symbol_rate=symbol_rate,
            ),
            definition.name,
            str(definition.metadata.get("version") or "unknown"),
        ]

    @staticmethod
    def _hash_message_identity(identity):
        payload = json.dumps(
            identity,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")

        return hashlib.sha256(payload).hexdigest()

    def _save_decoded_message(
        self, message, decoder_timestamp, identity, occurrences, legacy_keys,
    ):
        from app.kowsar_telemetry import enrich_message
        from app.fossasat_telemetry import enrich_message as enrich_fossasat

        message = enrich_message(message)
        message = enrich_fossasat(message)
        normalized = normalize_message(message)

        from app.message_verification import enrich_message as verify_message
        normalized = verify_message(normalized)
        if identity is None:
            return self.message_saver(normalized)

        timestamp = normalized["captured_at"] if decoder_timestamp is not None else None
        payload = normalized["payload_hex"]
        content = normalized["message_content"] if payload is None else None
        # gr-satellites KISS timestamps reflect decoder processing
        # time rather than a deterministic IQ sample position.
        unstable_kiss_timestamp = (
            normalized["decoder"] == "gr-satellites"
            and normalized["message_type"] == "kiss_frame"
            and normalized["decode_status"] == "decoded"
            and normalized["metadata"].get("decoder_output_format") == "kiss"
            and bool(payload)
        )

        if unstable_kiss_timestamp:
            frame = (normalized["message_type"], payload, content, None)
            identity_version = "kiss-frame-v3"
        else:
            frame = (normalized["message_type"], payload, content, timestamp)
            identity_version = "frame-v2"

        occurrence = occurrences[frame]
        occurrences[frame] += 1
        normalized["dedupe_key"] = self._hash_message_identity([
            identity_version, *identity, *frame, occurrence,
        ])

        with database.reconcile_legacy_frame_keys(
            legacy_keys,
            timestamp,
            kiss_identity=identity if unstable_kiss_timestamp else None,
        ):
            return self.message_saver(normalized)

    def _save_status(
        self,
        context,
        status,
        decoder_name=None,
        error=None,
        dedupe_key=None,
    ):
        message = {
            "captured_at": datetime.now(timezone.utc),
            "norad_id": context["norad_id"],
            "satellite_name": context["satellite_name"],
            "frequency_hz": context["frequency_hz"],
            "modulation": context["modulation"],
            "protocol": context["protocol"],
            "decoder": decoder_name,
            "decode_status": status,
            "dedupe_key": dedupe_key,
            "raw_file_path": context.get("raw_file_path"),
            "capture_session_key": context.get(
                "capture_session_key"
            ),
            "capture_segment_id": context.get(
                "capture_segment_id"
            ),
            "metadata": {
                "pipeline": "decoder_pipeline",
                "error": str(error) if error else None,
            },
        }

        return self.message_saver(message)

    def process(
        self,
        iq_data: bytes,
        context: dict[str, Any],
        data_formats=None,
        symbol_rate=None,
    ):
        """
        Decode one IQ input and archive every returned message.

        Decoder call signature:
            decoder(iq_data, context)

        Decoder output:
            A dictionary, MessageRecord, or iterable of messages.

        Returns a processing summary.
        """
        if not isinstance(iq_data, (bytes, bytearray, memoryview)):
            raise TypeError("iq_data must be bytes-like")

        if not iq_data:
            raise ValueError("iq_data cannot be empty")

        normalized_context = self._normalize_context(context)

        compatible = self.registry.find_compatible(
            protocols=[normalized_context["protocol"]],
            modulations=[normalized_context["modulation"]],
            data_formats=data_formats,
            symbol_rate=symbol_rate,
            norad_id=normalized_context["norad_id"],
            frequency_hz=normalized_context["frequency_hz"],
            available_only=True,
        )

        if not compatible:
            message_id = self._save_status(
                normalized_context,
                "unsupported",
                error="No compatible decoder is available",
            )

            return {
                "status": "unsupported",
                "decoder": None,
                "messages_saved": 1,
                "message_ids": [message_id],
            }

        definition = compatible[0]

        decoder_context = {
            **normalized_context,
            "data_formats": list(data_formats or []),
            "symbol_rate": symbol_rate,
        }

        try:
            with self._decoder_lock:
                decoded = definition.decoder(
                    bytes(iq_data),
                    decoder_context,
                )

                if (
                    decoded is not None
                    and not isinstance(decoded, dict)
                    and not hasattr(decoded, "to_dict")
                ):
                    decoded = list(decoded)
        except Exception as exc:
            message_id = self._save_status(
                normalized_context,
                "failed",
                decoder_name=definition.name,
                error=exc,
            )
            return {
                "status": "failed",
                "decoder": definition.name,
                "messages_saved": 1,
                "message_ids": [message_id],
                "error": str(exc),
            }

        if decoded is None:
            decoded_messages = []
        elif isinstance(decoded, (dict,)):
            decoded_messages = [decoded]
        elif hasattr(decoded, "to_dict"):
            decoded_messages = [decoded]
        else:
            try:
                decoded_messages = list(decoded)
            except TypeError as exc:
                message_id = self._save_status(
                    normalized_context,
                    "failed",
                    decoder_name=definition.name,
                    error="Decoder returned an invalid result",
                )
                return {
                    "status": "failed",
                    "decoder": definition.name,
                    "messages_saved": 1,
                    "message_ids": [message_id],
                    "error": str(exc),
                }

        if not decoded_messages:
            message_id = self._save_status(
                normalized_context,
                "partial",
                decoder_name=definition.name,
                error="Decoder returned no messages",
            )
            return {
                "status": "partial",
                "decoder": definition.name,
                "messages_saved": 1,
                "message_ids": [message_id],
            }

        saved_ids = []
        failures = []

        identity = self._message_identity(
            normalized_context, definition, data_formats=data_formats, symbol_rate=symbol_rate,
        )
        legacy_keys = frozenset(
            self._hash_message_identity([*identity, index])
            for index in range(len(decoded_messages))
        ) if identity is not None else frozenset()
        occurrences = Counter()

        for decoded_message in decoded_messages:
            if hasattr(decoded_message, "to_dict"):
                decoded_message = decoded_message.to_dict()

            if not isinstance(decoded_message, dict):
                failures.append(
                    "Decoder output must contain dictionaries"
                )
                continue

            message = {
                **decoded_message,
                "captured_at": decoded_message.get(
                    "captured_at",
                    datetime.now(timezone.utc),
                ),
                "norad_id": normalized_context["norad_id"],
                "satellite_name": normalized_context["satellite_name"],
                "frequency_hz": normalized_context["frequency_hz"],
                "modulation": normalized_context["modulation"],
                "protocol": normalized_context["protocol"],
                "decoder": definition.name,
                "decoder_version": str(
                    definition.metadata.get("version") or "unknown"
                ),
                "raw_file_path": normalized_context.get(
                    "raw_file_path"
                ),
                "capture_session_key": normalized_context.get(
                    "capture_session_key"
                ),
                "capture_segment_id": normalized_context.get(
                    "capture_segment_id"
                ),
                "metadata": {
                    **decoded_message.get("metadata", {}),
                    **self._decoder_metadata(definition),
                },
            }

            try:
                message_id = self._save_decoded_message(
                    message, decoded_message.get("captured_at"), identity, occurrences, legacy_keys,
                )
                saved_ids.append(message_id)
            except (MessageValidationError, TypeError, ValueError) as exc:
                failures.append(str(exc))

        if failures and saved_ids:
            status = "partial"
        elif failures:
            status = "failed"
        else:
            status = "decoded"

        if failures:
            status_message_id = self._save_status(
                normalized_context,
                status,
                decoder_name=definition.name,
                error="; ".join(failures),
            )
            saved_ids.append(status_message_id)
        return {
            "status": status,
            "decoder": definition.name,
            "messages_saved": len(saved_ids),
            "message_ids": saved_ids,
            "errors": failures,
        }

    def process_recording(
        self,
        iq_file_path,
        context,
        data_formats=None,
        symbol_rate=None,
        chunk_size=None,
        track_decode_job=False,
        *,
        enqueue_only=False,
    ):
        """
        Decode a stored IQ recording using a streaming chunk iterator.

        Streaming decoder call signature:
            decoder(iq_chunks, context)

        The decoder must consume the iterator incrementally.
        """
        if enqueue_only and not (
            track_decode_job and context.get("capture_segment_id")
            and context.get("capture_session_key")
        ):
            raise ValueError("Enqueue-only decode requires a tracked capture segment")

        if self.iq_storage is None:
            raise DecoderPipelineError(
                "IQStorage must be provided for file-based processing"
            )

        recording = self.iq_storage.read_recording(iq_file_path)

        normalized_context = self._normalize_context(context)
        normalized_context["raw_file_path"] = recording["iq_file_path"]
        if data_formats is None:
            data_formats = normalized_context.get("data_formats")

        if isinstance(data_formats, str):
            data_formats = [data_formats]
        else:
            data_formats = list(data_formats or [])

        if symbol_rate is None:
            symbol_rate = normalized_context.get("symbol_rate")
        signal_key = build_signal_key(
            normalized_context,
            data_formats=data_formats,
            symbol_rate=symbol_rate,
        )
        if track_decode_job:
            segment_id = normalized_context.get(
                "capture_segment_id"
            )

            session_key = normalized_context.get(
                "capture_session_key"
            )

            if segment_id and session_key:
                existing_jobs = [
                    job
                    for job in database.get_decode_jobs_for_segment(
                        segment_id
                    )
                    if (
                        job["norad_id"]
                        == normalized_context["norad_id"]
                        and job["capture_session_key"]
                        == session_key
                        and job["signal_key"]
                        == signal_key
                    )
                ]

                if len(existing_jobs) > 1:
                    raise DecoderPipelineError(
                        "Multiple decode jobs exist for the "
                        "same capture segment and signal"
                    )

                if existing_jobs:
                    job_id = existing_jobs[0]["id"]
                    if enqueue_only:
                        return {"status": "queued", "job_id": job_id}
                    return self.retry_decode_job(job_id)

        compatible = self.registry.find_compatible(
            protocols=[normalized_context["protocol"]],
            modulations=[normalized_context["modulation"]],
            data_formats=data_formats,
            symbol_rate=symbol_rate,
            norad_id=normalized_context["norad_id"],
            frequency_hz=normalized_context["frequency_hz"],
            available_only=True,
        )

        if not compatible:
            message_id = self._save_status(
                normalized_context,
                "unsupported",
                error="No compatible decoder is available",
                dedupe_key=(
                    f"unsupported:{normalized_context['capture_segment_id']}:{signal_key}"
                    if track_decode_job and normalized_context.get("capture_segment_id")
                    else None
                ),
            )
            return {
                "status": "unsupported",
                "decoder": None,
                "messages_saved": 1,
                "message_ids": [message_id],
            }

        definition = compatible[0]
        decode_job_id = None

        if track_decode_job:
            capture_segment_id = normalized_context.get(
                "capture_segment_id"
            )
            capture_session_key = normalized_context.get(
                "capture_session_key"
            )

            if capture_segment_id and capture_session_key:
                decoder_version = str(
                    definition.metadata.get("version") or "unknown"
                )

                decode_job_id = database.create_decode_job(
                    capture_segment_id=capture_segment_id,
                    capture_session_key=capture_session_key,
                    norad_id=normalized_context["norad_id"],
                    decoder_name=definition.name,
                    decoder_version=decoder_version,
                    signal_key=signal_key,
                    decode_context={
                        "iq_file_path": str(
                            recording["iq_file_path"]
                        ),
                        "iq_sha256": recording["sha256"],
                        "context": normalized_context,
                        "data_formats": list(data_formats or []),
                        "symbol_rate": symbol_rate,
                        "chunk_size": chunk_size,
                    },
                )

                if enqueue_only:
                    return {"status": "queued", "job_id": decode_job_id}
                return self.retry_decode_job(decode_job_id)

        return self._decode_recording_with_definition(
            recording=recording,
            normalized_context=normalized_context,
            definition=definition,
            data_formats=data_formats,
            symbol_rate=symbol_rate,
            chunk_size=chunk_size,
            decode_job_id=decode_job_id,
        )

    def retry_decode_job(self, job_id):
        job = database.get_decode_job(job_id)

        if job is None:
            raise DecoderPipelineError(
                f"Decode job {job_id} does not exist"
            )

        attempt_count = database.claim_decode_job(job_id)
        if attempt_count is None:
            job = database.get_decode_job(job_id)

            return {
                "status": job["status"],
                "decoder": job["decoder_name"],
                "messages_saved": 0,
                "message_ids": [],
                "already_processed": True,
            }

        with database.decode_claim_scope(job_id, attempt_count):
            return self._run_claimed_decode_job(job, attempt_count)

    def _run_claimed_decode_job(self, job, attempt_count):
        job_id = job["id"]

        def fail_job(error, retryable=False):
            error = str(error)

            finished = database.finish_decode_job(
                job_id,
                "failed",
                error=error,
                retryable=retryable,
                expected_attempt=attempt_count,
            )

            if not finished:
                raise DecoderPipelineError(
                    f"Could not finish decode job {job_id}"
                )

            return {
                "status": "failed",
                "decoder": job["decoder_name"],
                "messages_saved": 0,
                "message_ids": [],
                "error": error,
            }

        try:
            saved = json.loads(job["decode_context"])

            if not isinstance(saved, dict):
                raise ValueError(
                    "Decode context must be a dictionary"
                )

            required_fields = {
                "iq_file_path",
                "context",
                "data_formats",
                "symbol_rate",
                "chunk_size",
            }

            if not required_fields.issubset(saved):
                raise ValueError(
                    "Stored decode context is incomplete"
                )

            iq_file_path = saved["iq_file_path"]

            if (
                not isinstance(iq_file_path, str)
                or not iq_file_path.strip()
            ):
                raise ValueError(
                    "Stored IQ file path is invalid"
                )

            normalized_context = self._normalize_context(
                saved["context"]
            )

            if (
                normalized_context["norad_id"]
                != job["norad_id"]
                or normalized_context.get("capture_segment_id")
                != job["capture_segment_id"]
                or normalized_context.get("capture_session_key")
                != job["capture_session_key"]
                or normalized_context.get("raw_file_path")
                != iq_file_path
            ):
                raise ValueError(
                    "Stored context does not match decode job"
                )

            data_formats = saved["data_formats"]
            symbol_rate = saved["symbol_rate"]
            chunk_size = saved["chunk_size"]

            if not isinstance(data_formats, list):
                raise ValueError(
                    "Stored data formats are invalid"
                )
            expected_signal_key = build_signal_key(
                normalized_context,
                data_formats=data_formats,
                symbol_rate=symbol_rate,
            )

            stored_signal_key = job["signal_key"]

            if (
                stored_signal_key
                and not stored_signal_key.startswith("legacy:")
                and stored_signal_key != expected_signal_key
            ):
                raise ValueError(
                    "Stored signal identity does not match decode job"
                )

            if chunk_size is not None:
                chunk_size = int(chunk_size)

                if chunk_size <= 0:
                    raise ValueError(
                        "Stored chunk size is invalid"
                    )

        except Exception as exc:
            return fail_job(
                f"Invalid stored decode context: {exc}"
            )

        try:
            definition = self.registry.get(
                job["decoder_name"]
            )

            if definition is None:
                return fail_job(
                    "Original decoder is not registered"
                )

            decoder_version = str(
                definition.metadata.get("version") or "unknown"
            )

            if decoder_version != job["decoder_version"]:
                return fail_job(
                    "Original decoder version does not match"
                )

            if not definition.available:
                return fail_job(
                    "Original decoder is unavailable",
                    retryable=True,
                )

            if self.iq_storage is None:
                return fail_job(
                    "IQ storage is unavailable",
                    retryable=True,
                )

            try:
                recording = self.iq_storage.read_recording(
                    iq_file_path
                )
            except Exception as exc:
                return fail_job(
                    f"Original IQ recording cannot be read: {exc}"
                )

            original_sha256 = saved.get("iq_sha256")

            if original_sha256 is not None:
                if recording["sha256"] != original_sha256:
                    return fail_job(
                        "Original IQ recording SHA-256 does not match"
                    )

            return self._decode_recording_with_definition(
                recording=recording,
                normalized_context=normalized_context,
                definition=definition,
                data_formats=data_formats,
                symbol_rate=symbol_rate,
                chunk_size=chunk_size,
                decode_job_id=job_id,
                attempt_count=attempt_count,
            )

        except Exception as unexpected_retry_error:
            try:
                current_job = database.get_decode_job(job_id)

                if (
                    current_job is not None
                    and current_job["status"] == "processing"
                ):
                    database.finish_decode_job(
                        job_id,
                        "failed",
                        error=str(unexpected_retry_error),
                        expected_attempt=attempt_count,
                    )

            except Exception:
                pass

            raise

    def _decode_recording_with_definition(
        self,
        recording,
        normalized_context,
        definition,
        data_formats=None,
        symbol_rate=None,
        chunk_size=None,
        decode_job_id=None,
        attempt_count=None,
    ):
        decoder_context = {}

        from app.science_rf import measure
        diagnostic = measure(recording, normalized_context)

        def finish_job(status, error=None, *, retryable=True):
            if decode_job_id is not None:
                finished = database.finish_decode_job(
                    decode_job_id,
                    status,
                    error=error,
                    retryable=retryable,
                    expected_attempt=attempt_count,
                    frame_counts={**(decoder_context.get("_frame_counts") or {}), **diagnostic} or None,
                    fallback_engine=decoder_context.get("_fallback_engine"),
                )
                if not finished:
                    raise DecoderPipelineError(
                        f"Could not finish decode job {decode_job_id}"
                    )

        try:
            decoder_context = {
                **normalized_context,
                "data_formats": list(data_formats or []),
                "symbol_rate": symbol_rate,
                "iq_recording": recording,
                "input_mode": "stream",
            }

            if definition.name == "orbcomm":
                import sqlite3
                try:
                    with database.get_connection() as db:
                        db.execute("PRAGMA busy_timeout=100")
                        decoder_context["orbcomm_busy"] = db.execute(
                            "SELECT 1 FROM decode_jobs WHERE status='pending' LIMIT 1 OFFSET 19"
                        ).fetchone() is not None
                except sqlite3.Error:
                    decoder_context["orbcomm_busy"] = True

            try:
                from app.iq_window_decoder import decode_windows

                with self._decoder_lock:
                    decoded = decode_windows(
                        definition.decoder,
                        recording,
                        decoder_context,
                        definition.name,
                        chunk_size=chunk_size,
                        read_full_recording=lambda: (
                            self.iq_storage.read_recording_chunks(
                                recording["iq_file_path"],
                                chunk_size=chunk_size,
                            )
                        ),
                    )

                    if (
                        decoded is not None
                        and not isinstance(decoded, dict)
                        and not hasattr(decoded, "to_dict")
                    ):
                        decoded = list(decoded)

            except Exception as exc:
                message_id = self._save_status(
                    normalized_context,
                    "failed",
                    decoder_name=definition.name,
                    error=exc,
                )
                finish_job("failed", error=str(exc), retryable=getattr(exc, "retryable", True))
                return {
                    "status": "failed",
                    "decoder": definition.name,
                    "messages_saved": 1,
                    "message_ids": [message_id],
                    "error": str(exc),
                }

            if decoded is None:
                decoded_messages = []
            elif isinstance(decoded, dict):
                decoded_messages = [decoded]
            elif hasattr(decoded, "to_dict"):
                decoded_messages = [decoded]
            else:
                try:
                    decoded_messages = list(decoded)
                except TypeError as exc:
                    message_id = self._save_status(
                        normalized_context,
                        "failed",
                        decoder_name=definition.name,
                        error="Decoder returned an invalid result",
                    )
                    finish_job("failed", error=str(exc))
                    return {
                        "status": "failed",
                        "decoder": definition.name,
                        "messages_saved": 1,
                        "message_ids": [message_id],
                        "error": str(exc),
                    }

            if not decoded_messages:
                reason = decoder_context.get("_no_output", "Decoder returned no messages")
                message_id = self._save_status(
                    normalized_context,
                    "partial",
                    decoder_name=definition.name,
                    error=reason,
                )
                finish_job("partial", error=reason)
                return {
                    "status": "partial",
                    "decoder": definition.name,
                    "messages_saved": 1,
                    "message_ids": [message_id],
                }

            saved_ids = []
            failures = []

            identity = self._message_identity(
                normalized_context, definition, data_formats=data_formats, symbol_rate=symbol_rate,
            )
            legacy_keys = frozenset(
                self._hash_message_identity([*identity, index])
                for index in range(len(decoded_messages))
            ) if identity is not None else frozenset()
            occurrences = Counter()

            for decoded_message in decoded_messages:
                if hasattr(decoded_message, "to_dict"):
                    decoded_message = decoded_message.to_dict()

                if not isinstance(decoded_message, dict):
                    failures.append(
                        "Decoder output must contain dictionaries"
                    )
                    continue

                message = {
                    **decoded_message,
                    "captured_at": decoded_message.get(
                        "captured_at",
                        datetime.now(timezone.utc),
                    ),
                    "norad_id": normalized_context["norad_id"],
                    "satellite_name": normalized_context["satellite_name"],
                    "frequency_hz": normalized_context["frequency_hz"],
                    "modulation": normalized_context["modulation"],
                    "protocol": normalized_context["protocol"],
                    "decoder": definition.name,
                    "decoder_version": str(
                        definition.metadata.get("version") or "unknown"
                    ),
                    "raw_file_path": normalized_context["raw_file_path"],
                    "capture_session_key": normalized_context.get(
                        "capture_session_key"
                    ),
                    "capture_segment_id": normalized_context.get(
                        "capture_segment_id"
                    ),
                    "metadata": {
                        **decoded_message.get("metadata", {}),
                        **self._decoder_metadata(definition),
                        "input_mode": "stream",
                        "recording_file_size_bytes": recording[
                            "file_size_bytes"
                        ],
                    },
                }

                try:
                    message_id = self._save_decoded_message(
                        message, decoded_message.get("captured_at"), identity, occurrences, legacy_keys,
                    )
                    saved_ids.append(message_id)
                except (MessageValidationError, TypeError, ValueError) as exc:
                    failures.append(str(exc))

            if failures and saved_ids:
                status = "partial"
            elif failures:
                status = "failed"
            else:
                status = "decoded"

            if failures:
                status_message_id = self._save_status(
                    normalized_context,
                    status,
                    decoder_name=definition.name,
                    error="; ".join(failures),
                )
                saved_ids.append(status_message_id)

            finish_job(status, error="; ".join(failures) if failures else None)
            return {
                "status": status,
                "decoder": definition.name,
                "messages_saved": len(saved_ids),
                "message_ids": saved_ids,
                "errors": failures,
            }

        except Exception as unexpected_decode_job_error:
            if decode_job_id is not None:
                try:
                    current_job = database.get_decode_job(
                        decode_job_id
                    )
                    if (
                        current_job is not None
                        and current_job["status"] == "processing"
                    ):
                        database.finish_decode_job(
                            decode_job_id,
                            "failed",
                            error=str(unexpected_decode_job_error),
                            expected_attempt=attempt_count,
                        )
                except Exception:
                    pass
            raise
