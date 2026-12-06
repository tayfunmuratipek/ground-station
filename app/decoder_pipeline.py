from datetime import datetime, timezone
from typing import Any
from app.iq_storage import IQStorage
from app.database import save_message
from app import database
from app.decoder_registry import DecoderRegistry
from app.message_archive import MessageValidationError, normalize_message
import hashlib
import json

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
    def _message_dedupe_key(context, definition, output_index):
        segment_id = context.get("capture_segment_id")

        if segment_id is None:
            return None

        identity = [
            context.get("capture_session_key"),
            segment_id,
            context["norad_id"],
            definition.name,
            str(definition.metadata.get("version") or "unknown"),
            output_index,
        ]

        payload = json.dumps(
            identity,
            separators=(",", ":"),
            ensure_ascii=True,
        ).encode("utf-8")

        return hashlib.sha256(payload).hexdigest()

    def _save_status(
        self,
        context,
        status,
        decoder_name=None,
        error=None,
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
            decoded = definition.decoder(
                bytes(iq_data),
                decoder_context,
            )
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

        for output_index, decoded_message in enumerate(decoded_messages):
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
                "dedupe_key": self._message_dedupe_key(
                    normalized_context,
                    definition,
                    output_index,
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
                normalized_message = normalize_message(message)
                message_id = self.message_saver(
                    normalized_message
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
    ):
        """
        Decode a stored IQ recording using a streaming chunk iterator.

        Streaming decoder call signature:
            decoder(iq_chunks, context)

        The decoder must consume the iterator incrementally.
        """
        if self.iq_storage is None:
            raise DecoderPipelineError(
                "IQStorage must be provided for file-based processing"
            )

        recording = self.iq_storage.read_recording(iq_file_path)

        normalized_context = self._normalize_context(context)
        normalized_context["raw_file_path"] = recording["iq_file_path"]

        compatible = self.registry.find_compatible(
            protocols=[normalized_context["protocol"]],
            modulations=[normalized_context["modulation"]],
            data_formats=data_formats,
            symbol_rate=symbol_rate,
            norad_id=normalized_context["norad_id"],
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
                )

                job = database.get_decode_job(decode_job_id)

                if job["status"] in (
                    "decoded",
                    "partial",
                    "unsupported",
                    "processing",
                ):
                    return {
                        "status": job["status"],
                        "decoder": definition.name,
                        "messages_saved": 0,
                        "message_ids": [],
                        "already_processed": True,
                    }

                if not database.start_decode_job(decode_job_id):
                    job = database.get_decode_job(decode_job_id)
                    return {
                        "status": job["status"],
                        "decoder": definition.name,
                        "messages_saved": 0,
                        "message_ids": [],
                        "already_processed": True,
                    }

        def finish_job(status, error=None):
            if decode_job_id is not None:
                finished = database.finish_decode_job(
                    decode_job_id,
                    status,
                    error=error,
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

            try:
                iq_chunks = self.iq_storage.read_recording_chunks(
                    recording["iq_file_path"],
                    chunk_size=chunk_size,
                )

                decoded = definition.decoder(
                    iq_chunks,
                    decoder_context,
                )

            except Exception as exc:
                message_id = self._save_status(
                    normalized_context,
                    "failed",
                    decoder_name=definition.name,
                    error=exc,
                )
                finish_job("failed", error=str(exc))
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
                message_id = self._save_status(
                    normalized_context,
                    "partial",
                    decoder_name=definition.name,
                    error="Decoder returned no messages",
                )
                finish_job("partial", error="Decoder returned no messages")
                return {
                    "status": "partial",
                    "decoder": definition.name,
                    "messages_saved": 1,
                    "message_ids": [message_id],
                }

            saved_ids = []
            failures = []

            for output_index, decoded_message in enumerate(decoded_messages):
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
                    "dedupe_key": self._message_dedupe_key(
                        normalized_context,
                        definition,
                        output_index,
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
                    normalized_message = normalize_message(message)
                    message_id = self.message_saver(normalized_message)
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
                        )
                except Exception:
                    pass
            raise
