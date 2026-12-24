from app.transmitter_match import match
from app import frame_tools
import math
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from app.decoder_registry import DecoderDefinition

from app.iq_channelizer import IQChannelizer
from app.live_media import collect
from app.ax25_telemetry import information, numeric_telemetry, aprs_local
from app.iq_format_converter import IQFormatConverter
from app.kiss_parser import KISSParser
from app.storage_volume import StorageVolume
from app.signal_profiles import channel_profile


class GrSatellitesDecoderError(RuntimeError):
    """Raised when gr-satellites decoding fails."""


class GrSatellitesTimeout(GrSatellitesDecoderError):
    retryable = False


class GrSatellitesDecoder:
    """
    Run gr-satellites against a stored IQ recording.

    Input:
        Streaming ci8_interleaved IQ chunks.

    Processing:
        ci8_interleaved -> int16_interleaved_le
        -> gr-satellites -> KISS frames.

    Output:
        Normalized decoded message dictionaries.

    External telemetry submission is explicitly disabled.
    """

    NAME = "gr-satellites"
    INPUT_FORMAT = "ci8_interleaved"

    def __init__(
        self,
        executable="/usr/bin/gr_satellites",
        timeout_seconds=600,
        doppler_at=None,
        scratch_dir=None,
        scratch_max_bytes=2 * 1024**3,
        scratch_min_free_bytes=512 * 1024**2,
        scratch_volume=None,
    ):
        self.media_options = {}
        self.parsers = {}
        self.executable = str(executable)
        self.timeout_seconds = int(timeout_seconds)
        self.doppler_at = doppler_at
        self.scratch_dir = Path(scratch_dir) if scratch_dir else None
        self.scratch_max_bytes = int(scratch_max_bytes)
        self.scratch_min_free_bytes = int(scratch_min_free_bytes)
        self.scratch_volume = scratch_volume or StorageVolume()
        if self.scratch_max_bytes <= 0 or self.scratch_min_free_bytes < 0:
            raise ValueError("Invalid decoder scratch limits")

        if self.timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")

        if not self.executable:
            raise ValueError("executable cannot be empty")

    def __call__(self, iq_chunks, context):
        return self.decode(iq_chunks, context)

    @staticmethod
    def _get_recording_metadata(context):
        if not isinstance(context, dict):
            raise GrSatellitesDecoderError(
                "Decoder context must be a dictionary"
            )

        recording = context.get("iq_recording")

        if not isinstance(recording, dict):
            raise GrSatellitesDecoderError(
                "IQ recording metadata is missing"
            )

        metadata = recording.get("metadata")

        if not isinstance(metadata, dict):
            raise GrSatellitesDecoderError(
                "IQ recording metadata is invalid"
            )

        metadata = dict(metadata)

        if context.get("norad_id") is not None:
            metadata["norad_id"] = context["norad_id"]

        if context.get("satellite_name"):
            metadata["satellite_name"] = context["satellite_name"]

        return recording, metadata

    @staticmethod
    def _normalize_start_time(value):
        if not value:
            raise GrSatellitesDecoderError(
                "Recording start timestamp is missing"
            )

        try:
            timestamp = datetime.fromisoformat(
                str(value).replace("Z", "+00:00")
            )
        except (TypeError, ValueError) as exc:
            raise GrSatellitesDecoderError(
                "Invalid recording start timestamp"
            ) from exc

        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=timezone.utc)

        timestamp = timestamp.astimezone(timezone.utc)

        # gr-satellites expects an ISO timestamp. Its internal
        # timestamp implementation uses naive UTC datetimes.
        return timestamp.replace(tzinfo=None).isoformat(
            timespec="seconds"
        )

    @staticmethod
    def _validate_metadata(metadata):
        sample_format = metadata.get("sample_format")

        if sample_format != GrSatellitesDecoder.INPUT_FORMAT:
            raise GrSatellitesDecoderError(
                "Unsupported IQ sample format: "
                f"{sample_format!r}. "
                f"Expected {GrSatellitesDecoder.INPUT_FORMAT!r}"
            )

        try:
            norad_id = int(metadata["norad_id"])
            sample_rate_hz = int(metadata["sample_rate_hz"])
            center_frequency_hz = float(
                metadata["center_frequency_hz"]
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise GrSatellitesDecoderError(
                "Invalid or incomplete IQ recording metadata"
            ) from exc

        if norad_id <= 0:
            raise GrSatellitesDecoderError(
                "NORAD ID must be positive"
            )

        if sample_rate_hz <= 0:
            raise GrSatellitesDecoderError(
                "Sample rate must be positive"
            )

        if center_frequency_hz <= 0:
            raise GrSatellitesDecoderError(
                "Center frequency must be positive"
            )

        satellite_name = metadata.get("satellite_name")

        if not satellite_name:
            satellite_name = f"NORAD-{norad_id}"

        started_at = GrSatellitesDecoder._normalize_start_time(
            metadata.get("started_at")
        )

        return {
            "norad_id": norad_id,
            "satellite_name": str(satellite_name),
            "sample_rate_hz": sample_rate_hz,
            "center_frequency_hz": center_frequency_hz,
            "started_at": started_at,
        }

    def _write_converted_input(self, iq_chunks, input_path, available_bytes):
        total_bytes = 0
        with input_path.open("xb") as destination:
            for chunk in iq_chunks:
                if not isinstance(chunk, (bytes, bytearray, memoryview)):
                    raise GrSatellitesDecoderError("IQ source produced a non-bytes chunk")
                if not chunk:
                    continue

                converted_bytes = len(chunk) * 2
                if total_bytes + converted_bytes > available_bytes:
                    raise GrSatellitesDecoderError("Decoder scratch budget would be exceeded")
                self.scratch_volume.check(input_path)
                if shutil.disk_usage(input_path.parent).free - converted_bytes < self.scratch_min_free_bytes:
                    raise GrSatellitesDecoderError("Insufficient free disk space for decoder scratch")

                destination.write(IQFormatConverter.convert_chunk(chunk))
                destination.flush()
                total_bytes += converted_bytes

        if total_bytes == 0:
            raise GrSatellitesDecoderError("IQ recording contains no samples")
        return total_bytes

    def _run_gr_satellites(
        self,
        norad_id,
        sample_rate_hz,
        started_at,
        input_path,
        kiss_path,
    ):
        command = [
            self.executable,
            str(norad_id),
            "--rawint16",
            str(input_path),
            "--iq",
            "--samp_rate",
            str(sample_rate_hz),
            "--start_time",
            started_at,
            "--kiss_out",
            str(kiss_path),
        ]

        if self.scratch_dir and self.executable == "/usr/bin/gr_satellites":
            cache_key = norad_id
            if isinstance(norad_id, str) and norad_id.endswith(".yml"):
                cache_key = Path(norad_id).read_bytes()
            if cache_key not in self.media_options:
                try:
                    help_text = subprocess.run([self.executable, str(norad_id), "--help"],
                        capture_output=True, timeout=15, text=True, errors="replace").stdout
                except (OSError, subprocess.TimeoutExpired):
                    help_text = ""
                self.media_options[cache_key] = [opt for opt in ("--file_output_path","--image_output_path")
                    if opt in help_text.split() or opt+" " in help_text]
            if self.media_options[cache_key]:
                folder = input_path.parent / "products"
                folder.mkdir()
                for opt in self.media_options[cache_key]:
                    command.extend([opt, str(folder)])
        # CONNECTA T1.2 observed 1200 baud beacon.
        # Apply its deviation only to the selected waveform.
        if isinstance(norad_id, str) and norad_id.endswith(".yml"):
            import yaml
            waveform = yaml.safe_load(Path(norad_id).read_text())
            if int(waveform.get("norad", 0)) == 55012:
                transmitters = list(waveform["transmitters"].values())
                if len(transmitters) == 1:
                    tx = transmitters[0]
                    if (float(tx["frequency"]) == 401525000
                            and int(tx["baudrate"]) == 1200):
                        command.extend(["--deviation", "600"])

        environment = os.environ.copy()

        # Prevent external telemetry submission.
        environment["GR_SATELLITES_SUBMIT_TLM"] = "0"

        try:
            result = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=self.timeout_seconds,
                check=False,
                env=environment,
            )

        except subprocess.TimeoutExpired as exc:
            raise GrSatellitesTimeout(
                "gr-satellites execution timed out"
            ) from exc

        except OSError as exc:
            raise GrSatellitesDecoderError(
                f"Could not execute gr-satellites: {exc}"
            ) from exc

        if result.returncode != 0:
            error_output = (result.stderr or "").strip()

            if not error_output:
                error_output = (result.stdout or "").strip()

            error_output = error_output[-2000:]

            raise GrSatellitesDecoderError(
                "gr-satellites exited with code "
                f"{result.returncode}: {error_output}"
            )

        return {
            "return_code": result.returncode,
            "stdout": result.stdout or "",
            "stderr": result.stderr or "",
        }

    @staticmethod
    def _parse_messages(
        kiss_path,
        recording,
        metadata,
        normalized_metadata,
        counts=None,
    ):
        messages = []
        if counts is None:
            counts = {}

        raw_file_path = recording.get("iq_file_path")

        for frame in KISSParser.parse_file(kiss_path):
            # gr-satellites currently writes decoded data frames
            # with KISS command 0.
            if frame.command != 0:
                counts["control"] = counts.get("control", 0) + 1
                continue

            if not frame.payload:
                counts["empty"] = counts.get("empty", 0) + 1
                continue

            captured_at = (
                frame.captured_at
                or normalized_metadata["started_at"]
            )

            messages.append({
                "norad_id": normalized_metadata["norad_id"],
                "satellite_name": (
                    normalized_metadata["satellite_name"]
                ),
                "captured_at": captured_at,
                "frequency_hz": (
                    normalized_metadata["center_frequency_hz"]
                ),
                "decoder": GrSatellitesDecoder.NAME,
                "message_type": "kiss_frame",
                "message_content": frame.payload.hex(),
                "payload_hex": frame.payload.hex(),
                "decode_status": "decoded",
                "raw_file_path": raw_file_path,
                "metadata": {
                    "kiss_command": frame.command,
                    "sample_rate_hz": (
                        normalized_metadata["sample_rate_hz"]
                    ),
                    "input_sample_format": (
                        metadata["sample_format"]
                    ),
                    "decoder_output_format": "kiss",
                },
            })

        return messages

    def _prepare_channel(self, recording, metadata, chunks, frequency_hz, profile,
                         *, output_gain=1.0):
        """Center the selected downlink before invoking its decoder."""
        bandwidth_hz, minimum_rate_hz, _ = profile
        input_rate = metadata["sample_rate_hz"]
        if self.doppler_at is None:
            raise GrSatellitesDecoderError("Doppler provider is unavailable for channel extraction")

        decimation = next(
            (factor for factor in range(input_rate // minimum_rate_hz, 0, -1)
             if input_rate % factor == 0),
            1,
        )
        if input_rate < minimum_rate_hz:
            raise GrSatellitesDecoderError("IQ sample rate is too low for the channel profile")
        duration = (recording["file_size_bytes"] // 2) / input_rate
        started_at = datetime.fromisoformat(recording["metadata"]["started_at"])
        offsets = [*range(0, math.ceil(duration), 5), duration]
        track = [
            [offset, self.doppler_at(
                metadata["norad_id"], frequency_hz, started_at + timedelta(seconds=offset),
            )["doppler_shift_hz"]]
            for offset in offsets
        ]
        channelizer = IQChannelizer(
            input_rate, frequency_hz - metadata["center_frequency_hz"],
            bandwidth_hz, decimation, doppler_track=track,
            output_gain=output_gain,
        )
        metadata.update(
            center_frequency_hz=frequency_hz,
            sample_rate_hz=channelizer.output_rate_hz,
        )
        # Bound the FFT and complex work buffers even when storage yields large chunks.
        blocks = (
            chunk[offset:offset + 245_760]
            for chunk in chunks
            for offset in range(0, len(chunk), 245_760)
        )
        return channelizer.convert_chunks(blocks)

    def decode(self, iq_chunks, context):
        """
        Decode an IQ recording supplied as a streaming iterator.

        The original IQ recording is never modified.
        Temporary files are automatically removed.
        """
        recording, metadata = self._get_recording_metadata(context)

        normalized_metadata = self._validate_metadata(metadata)
        channel_context = {**context, "norad_id": normalized_metadata["norad_id"]}
        satellite = normalized_metadata["norad_id"]
        selected = None
        parser = getattr(self, "parsers", {}).get(satellite)
        if getattr(self, "waveforms", None) is not None:
            installed = self.waveforms.get(satellite)
            choice = match(installed, context.get("frequency_hz"), [context.get("protocol")],
                           [context.get("modulation")], context.get("symbol_rate"))
            if not choice:
                raise GrSatellitesDecoderError("Missing or ambiguous installed transmitter profile")
            name, baud = choice
            data = installed.get("data") or {}
            names = {(data.get(k) or {}).get("telemetry")
                     for k in installed["transmitters"][name].get("data", [])
                     if isinstance(k,str) and isinstance(data.get(k),dict)}
            names.discard(None)
            if len(names)==1:
                parser=names.pop()
            channel_context["symbol_rate"] = baud
            context["symbol_rate"] = baud
            transmitter = installed["transmitters"][name]
            transports = installed.get("transports") or {}
            required = set(transmitter.get("transports") or [])
            unused = set(transports) - required

            if (
                len(installed["transmitters"]) > 1
                or unused
                or satellite in getattr(self, "custom_profile_ids", set())
            ):
                selected = dict(
                    installed, transmitters={name: transmitter},
                )

                # Unused transport blocks can prevent GNU Radio from
                # terminating after the IQ file reaches EOF.
                if "transports" in installed:
                    selected["transports"] = {
                        key: value
                        for key, value in transports.items()
                        if key in required
                    }
        profile = channel_profile(channel_context)
        if profile is not None:
            iq_chunks = self._prepare_channel(
                recording, normalized_metadata, iq_chunks, float(context["frequency_hz"]), profile,
            )

        scratch_lock = nullcontext()
        if self.scratch_dir is not None:
            self.scratch_volume.prepare(self.scratch_dir)
            scratch_lock = self.scratch_volume.lock(self.scratch_dir)

        with scratch_lock as device:
            occupied = 0
            if self.scratch_dir is not None:
                occupied = sum(
                    path.stat().st_size
                    for path in self.scratch_dir.rglob("*")
                    if path.is_file()
                )
            available = self.scratch_max_bytes - occupied
            with tempfile.TemporaryDirectory(
                prefix="ground-station-gr-satellites-", dir=self.scratch_dir,
            ) as temp_dir:
                work_dir = Path(temp_dir)
                self.scratch_volume.check(work_dir)
                if device is not None and work_dir.stat().st_dev != device:
                    raise GrSatellitesDecoderError("Decoder scratch volume changed")

                converted_path = work_dir / "converted_int16.iq"
                kiss_path = work_dir / "decoded.kiss"
                input_bytes = self._write_converted_input(iq_chunks, converted_path, available)

                quality = "uncertain"
                if profile and getattr(self, "enable_direwolf", False) and channel_context.get("protocol") == "AX25":
                    from app.rf_quality import screen
                    quality = screen(converted_path, normalized_metadata["sample_rate_hz"],
                                     channel_context.get("symbol_rate"))
                    if quality == "constant":
                        context["_no_output"] = "Constant IQ channel"
                        return []
                if selected:
                    import yaml
                    path = work_dir / "selected.yml"
                    path.write_text(yaml.safe_dump(selected, sort_keys=False))
                    satellite = str(path.resolve())
                timeout_error = None
                try:
                    self._run_gr_satellites(
                        norad_id=satellite,
                        sample_rate_hz=normalized_metadata["sample_rate_hz"],
                        started_at=normalized_metadata["started_at"],
                        input_path=converted_path,
                        kiss_path=kiss_path,
                    )
                except GrSatellitesTimeout as exc:
                    # The child has exited. KISSParser only yields terminated
                    # frames. Never collect potentially incomplete media.
                    if not kiss_path.is_file() or kiss_path.is_symlink():
                        raise
                    timeout_error = exc

                products = [] if timeout_error else collect(work_dir / "products", metadata["started_at"])
                if products and not kiss_path.exists():
                    return products
                if not kiss_path.exists():
                    raise GrSatellitesDecoderError(
                        "gr-satellites did not create its KISS output file"
                    )
                if kiss_path.stat().st_size > available - input_bytes:
                    raise GrSatellitesDecoderError("Decoder output exceeded the scratch budget")
                counts = context["_frame_counts"] = {"samples": input_bytes // 4}
                messages = self._parse_messages(kiss_path, recording, metadata, normalized_metadata, counts)
                counts["kiss"] = len(messages)
                if timeout_error:
                    counts["timed_out"] = 1
                    if not messages:
                        raise timeout_error
                if (
                    normalized_metadata["norad_id"] == 46493
                    and channel_context.get("protocol") == "MOBITEX"
                ):
                    from app.mobitex_validation import filter_messages

                    messages = filter_messages(messages, counts)

                if channel_context.get("protocol") == "AX25":
                    valid = []
                    for message in messages:
                        info = information(bytes.fromhex(message["payload_hex"]))
                        if info is None:
                            continue
                        message["metadata"].update(aprs_local(info))
                        fields = numeric_telemetry(info)
                        if fields:
                            message["metadata"]["aprs_telemetry"] = fields
                            message["message_type"] = "aprs_telemetry"
                        valid.append(message)
                    counts["ax25_rejected"] = len(messages) - len(valid)
                    if not timeout_error and not valid and profile and quality != "quiet" and getattr(self, "enable_direwolf", False):
                        for frame in frame_tools.direwolf(converted_path, normalized_metadata["sample_rate_hz"],
                                                           context, self.timeout_seconds):
                            counts["direwolf"] = counts.get("direwolf",0) + 1
                            info = information(frame)
                            if info is None:
                                continue
                            fields = numeric_telemetry(info)
                            valid.append({
                                "message_type": "aprs_telemetry" if fields else "kiss_frame",
                                "message_content": frame.hex(), "payload_hex": frame.hex(),
                                "captured_at": normalized_metadata["started_at"],
                                "metadata": {"engine": "direwolf", "time_precision": "segment",
                                             "aprs_telemetry": fields, **aprs_local(info)},
                            })
                    if context.get("_fallback_engine"):
                        counts.setdefault("direwolf",0)
                        counts["direwolf_rejected"] = counts["direwolf"] - len(valid)
                    if not timeout_error and not valid and profile and quality != "quiet" and getattr(self,"enable_direwolf",False):
                        from app.extra_radio import afsk_fallback
                        valid = afsk_fallback(converted_path,normalized_metadata["sample_rate_hz"],
                                              context,normalized_metadata["started_at"])
                    messages = valid
                if timeout_error:
                    if not messages:
                        raise timeout_error
                    counts["recovered_before_timeout"] = len(messages)
                    for message in messages:
                        message["metadata"]["decoder_timed_out"] = True
                counts["accepted"] = len(messages)
                if not messages and not products:
                    if counts.get("mobitex_all_blocks_failed"):
                        context["_no_output"] = "Mobitex: all blocks failed CRC"
                    elif counts.get("mobitex_invalid_structure"):
                        context["_no_output"] = "Mobitex: invalid frame structure"
                    elif counts["kiss"] or counts.get("direwolf"):
                        context["_no_output"] = "AX25 address or structure rejected"
                    elif counts.get("empty") or counts.get("control"):
                        context["_no_output"] = "KISS control or empty only"
                    else:
                        context["_no_output"] = ("Quiet AX25 channel after primary decode"
                                                 if quality == "quiet" else "No KISS data frames")
                from app.protocol_payload import enrich_protocol
                enrich_protocol(messages, channel_context.get("protocol"))
                if str(normalized_metadata.get("norad_id")) == "55012":
                    from app.connecta_telemetry import parse
                    for message in messages:
                        meta = message.setdefault("metadata", {})
                        analysis = meta.get("protocol_analysis", {})
                        if not analysis.get("structure_valid"):
                            continue
                        body = bytes.fromhex(
                            analysis.get("information_hex", "")
                        )
                        decoded = parse(body)
                        if decoded:
                            meta["application_telemetry"] = decoded
                transport_chunks = []

                if str(channel_context.get("protocol") or "").upper() in {
                    "SATYAML.LILACSAT-1",
                    "LILACSAT-1",
                }:
                    from app.kiss_transport import reconstruct

                    transport_chunks = messages
                    messages, transport_stats = reconstruct(transport_chunks)

                    counts["transport_chunks"] = len(transport_chunks)
                    counts["transport_candidates"] = len(messages)
                    counts["transport_invalid_escape"] = transport_stats["invalid_escape"]
                    counts["transport_incomplete"] = transport_stats["incomplete"]
                    counts["transport_oversized"] = transport_stats["oversized"]

                frame_tools.enrich(messages, parser, normalized_metadata["norad_id"])
                from app.ssdv import extend
                extend(messages,context,normalized_metadata["started_at"])
                return transport_chunks + messages + products


def load_supported_norad_ids(
    yaml_directory="/usr/lib/python3/dist-packages/satellites/satyaml",
):
    directory = Path(yaml_directory)

    if not directory.is_dir():
        raise GrSatellitesDecoderError(
            f"Satellite profile directory not found: {directory}"
        )

    profile_files = sorted(
        list(directory.glob("*.yml"))
        + list(directory.glob("*.yaml"))
    )

    if not profile_files:
        raise GrSatellitesDecoderError(
            f"No satellite profiles found in: {directory}"
        )

    supported_norad_ids = set()

    for profile_path in profile_files:
        content = profile_path.read_text(
            encoding="utf-8",
            errors="strict",
        )

        matches = re.findall(
            r"^norad:\s*['\"]?(\d+)['\"]?\s*(?:#.*)?$",
            content,
            re.MULTILINE,
        )

        if len(matches) != 1:
            raise GrSatellitesDecoderError(
                f"Expected exactly one NORAD ID in {profile_path.name}"
            )

        norad_id = int(matches[0])

        if norad_id <= 0:
            raise GrSatellitesDecoderError(
                f"Invalid NORAD ID in {profile_path.name}"
            )

        if norad_id in supported_norad_ids:
            raise GrSatellitesDecoderError(
                f"Duplicate NORAD ID {norad_id} in satellite profiles"
            )

        supported_norad_ids.add(norad_id)

    return supported_norad_ids

from functools import lru_cache


@lru_cache(maxsize=2)
def installed_carriers(directory):
    """Match against installed demodulators, not a potentially newer catalog."""
    import yaml
    channels = {}
    waveforms = {}
    parsers = {}
    for path in Path(directory).glob("*.y*ml"):
        try:
            profile = yaml.safe_load(path.read_text())
            names = {v["telemetry"] for v in (profile.get("data") or {}).values()
                     if isinstance(v, dict) and re.fullmatch("[a-z][a-z0-9_]*", str(v.get("telemetry")))}
            if len(names) == 1:
                parsers[int(profile["norad"])] = names.pop()
            waveforms[int(profile["norad"])] = profile
            channels[int(profile["norad"])] = {
                float(tx["frequency"]) for tx in profile["transmitters"].values()
                if tx.get("frequency")
            }
        except (ValueError, KeyError, TypeError, AttributeError, OSError, yaml.YAMLError):
            continue
    return channels, parsers, waveforms


def register_gr_satellites_decoder(
    registry,
    executable="/usr/bin/gr_satellites",
    timeout_seconds=600,
    *,
    doppler_at=None,
    scratch_dir=None,
    scratch_max_bytes=2 * 1024**3,
    scratch_min_free_bytes=512 * 1024**2,
    scratch_volume=None,
    custom_profile_directory=None,
):
    executable_path = Path(executable)
    profile_directory = (
        "/usr/lib/python3/dist-packages/satellites/satyaml"
    )

    supported_norad_ids = set()
    profile_error = None

    try:
        supported_norad_ids = load_supported_norad_ids(
            profile_directory
        )
    except (GrSatellitesDecoderError, OSError) as exc:
        profile_error = str(exc)

    executable_available = (
        executable_path.is_file()
        and os.access(executable_path, os.X_OK)
    )

    available = (
        executable_available
        and bool(supported_norad_ids)
    )

    decoder = GrSatellitesDecoder(
        executable=executable,
        timeout_seconds=timeout_seconds,
        doppler_at=doppler_at,
        scratch_dir=scratch_dir,
        scratch_max_bytes=scratch_max_bytes,
        scratch_min_free_bytes=scratch_min_free_bytes,
        scratch_volume=scratch_volume,
    )

    carriers, decoder.parsers, decoder.waveforms = (installed_carriers(profile_directory)
        if available else ({}, {}, {}))
    decoder.custom_profile_ids = set()

    if available and custom_profile_directory is not None:
        custom_directory = Path(custom_profile_directory)
        supported_norad_ids = set(supported_norad_ids)

        custom_carriers, custom_parsers, custom_waveforms = (
            installed_carriers(str(custom_directory))
        )

        approved_ids = {
            101098,  # ERMINAZ-2U
            101095,  # ERMINAZ-2V
            101094,  # ERMINAZ-2X
            67290,   # SAKHACUBE-CHOLBON
            59112,   # SONATE-2
            61781,   # ASRTU-1
            61784,   # SAMSAT-IONOSPHERE
            66778,   # FORESAIL-1 PRIME
            46493,   # DEKART
        }

        carriers = dict(carriers)
        decoder.parsers = dict(decoder.parsers)
        decoder.waveforms = dict(decoder.waveforms)

        for nid in approved_ids:
            if nid not in custom_waveforms:
                continue

            if not custom_carriers.get(nid):
                continue

            # DEKART requires the corrected 1200 Hz deviation.
            if nid in supported_norad_ids and nid != 46493:
                continue

            carriers[nid] = custom_carriers[nid]
            decoder.waveforms[nid] = custom_waveforms[nid]

            if nid in custom_parsers:
                decoder.parsers[nid] = custom_parsers[nid]
            elif nid == 46493:
                decoder.parsers.pop(nid, None)

            supported_norad_ids.add(nid)
            decoder.custom_profile_ids.add(nid)

    decoder.enable_direwolf = True
    definition = DecoderDefinition(
        name="gr-satellites",
        description=(
            "Satellite-profile-based demodulation "
            "and deframing using gr-satellites"
        ),
        available=available,
        decoder=decoder if available else None,
        metadata={
            "executable": str(executable_path),
            "integration": "subprocess",
            "output_format": "KISS",
            "profile_directory": profile_directory,
            "profile_count": len(supported_norad_ids),
            "custom_profile_count": len(decoder.custom_profile_ids),
            "profile_error": profile_error,
        },
        waveforms=decoder.waveforms,
        carriers=carriers,
        fallback=True,
        supported_norad_ids=supported_norad_ids,
    )

    return registry.register(definition)
