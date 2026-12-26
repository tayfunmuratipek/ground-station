"""Offline products from one frequency-corrected recording at a time."""
from pathlib import Path
import shutil
import logging
import subprocess
import tempfile

from app.decoder_registry import DecoderDefinition
from app.gr_satellites_decoder import GrSatellitesDecoder
from app.live_media import collect
from app.signal_profiles import channel_profile


class ChannelDecoder(GrSatellitesDecoder):
    def decode(self, iq_chunks, context):
        recording, raw = self._get_recording_metadata(context)
        meta = self._validate_metadata(raw)
        cw = context["protocol"] == "CW"
        chunks = self._prepare_channel(
            recording, meta, iq_chunks,
            context["frequency_hz"],
            channel_profile(context),
            output_gain=None if cw else 1.0,
        )
        with tempfile.TemporaryDirectory(prefix="gs-channel-", dir="/var/tmp") as tmp:
            root = Path(tmp)
            if shutil.disk_usage(root).free < 1024**3:
                raise RuntimeError("Decoder scratch budget would be exceeded")
            iq = root / "input.s8"
            budget = (640 if context["protocol"] == "LRPT" else 128) * 1024**2
            with iq.open("wb") as stream:
                for block in chunks:
                    if stream.tell()+len(block) > budget:
                        raise ValueError("Decoder scratch budget would be exceeded")
                    stream.write(block)
            if cw:
                from app.cw_gain import quantize_cw

                data, gain = quantize_cw(iq.read_bytes())
                iq.write_bytes(data)
                context["_cw_output_gain"] = gain

            messages = self.process(
                iq, meta["sample_rate_hz"],
                raw["started_at"], context,
            )

            if cw:
                for message in messages:
                    message.setdefault("metadata", {})[
                        "channel_output_gain"
                    ] = gain

            return messages


class Meteor(ChannelDecoder):
    def decode(self, iq_chunks, context):
        from app.meteor_merge import attempt
        recording, raw = self._get_recording_metadata(context)
        self._validate_metadata(raw)
        counts = {}
        fallback = []
        try:
            products = attempt(recording, raw, context, counts, self.doppler_at)
            counts["cadu_valid"] = int(counts.get("cadu_merged", 0))
            if products and counts.get("merged_strip_width"):
                fallback = products
            elif products:
                context["_frame_counts"] = counts
                return products
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            logging.getLogger(__name__).warning("LRPT merge unavailable: %s", exc)
        try:
            products = super().decode(iq_chunks, context)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            if not fallback:
                persisted = context.setdefault("_frame_counts", {})
                valid = max(
                    persisted.get("cadu_valid", 0),
                    counts.get("cadu_valid", 0),
                    counts.get("cadu_merged", 0),
                )
                persisted.update(counts)
                persisted["cadu_valid"] = valid
                raise
            logging.getLogger(__name__).warning("Keeping merged strip after tracked trial failed: %s", exc)
            counts["tracked_failed"] = 1
            products = []
        if fallback and (not products or
                products[0]["metadata"].get("lrpt_strip", {}).get("width", 1569) < counts["merged_strip_width"]):
            products = fallback
            context.pop("_no_output", None)
        persisted = context.setdefault("_frame_counts", {})
        valid = max(
            persisted.get("cadu_valid", 0),
            counts.get("cadu_valid", 0),
            counts.get("cadu_merged", 0),
        )
        persisted.update(counts)
        persisted["cadu_valid"] = valid
        if not products and counts.get("cadu_merged"):
            context["_no_output"] = "Meteor CADU without supported image"
        return products

    def process(self, iq, rate, start, context):
        from app.lrpt_strips import recover, narrow
        log = logging.getLogger(__name__)
        errors, best, counts = [], None, {}
        context["_frame_counts"] = counts
        for suffix, trial in (("", "standard"), ("_80k", "80k"), ("", "narrow")):
            if trial == "narrow" and (not iq.is_file() or rate < 192000 or
                    iq.stat().st_size > 256*1024**2 or
                    shutil.disk_usage(iq.parent).free < iq.stat().st_size+512*1024**2):
                continue
            pipeline = "meteor_m2-x_lrpt" + suffix
            try:
                with tempfile.TemporaryDirectory(dir=iq.parent) as tmp:
                    work = Path(tmp)
                    source = iq.resolve()
                    out = work/"out"
                    if trial == "narrow":
                        source = work/"filtered.s8"
                        narrow(iq, source, rate)
                    with tempfile.TemporaryFile(dir=work) as diagnostics:
                        subprocess.run(["/usr/bin/satdump",pipeline,"baseband",str(source),str(out),
                                        "--samplerate",str(rate),"--baseband_format","s8",
                                        "--rs_usecheck","true","--fill_missing","false"],
                                       cwd=work,stdout=diagnostics,stderr=subprocess.STDOUT,
                                       check=True,timeout=180 if trial=="narrow" else 600)
                        diagnostics.seek(max(0,diagnostics.tell()-1500))
                        log.info("SatDump %s tail %r", pipeline, diagnostics.read())
                    paths = [p for p in out.rglob("*.cadu") if p.is_file()
                             and not p.is_symlink() and p.resolve().is_relative_to(out.resolve())]
                    frames = sum(p.stat().st_size//1024 for p in paths)
                    counts["cadu_"+trial] = frames
                    from app.meteor_merge import ingest
                    pool = {}
                    for path in paths:
                        ingest(pool, path)
                    vcid5 = sum(frame is not None for frame in pool.values())
                    counts["cadu_valid"] = max(
                        counts.get("cadu_valid", 0), vcid5
                    )
                    if not vcid5:
                        continue
                    from app.meteor_media import collect_meteor

                    images = collect_meteor(
                        out/"MSU-MR",
                        start,
                        vcid5_blocks=vcid5,
                    )
                    log.info("SatDump %s trial=%s CADU blocks=%d images=%d",pipeline,trial,frames,len(images))
                    for image in images:
                        image["metadata"].update(pipeline=pipeline,cadu_blocks=frames,vcid5_blocks=vcid5,trial=trial)
                    if images:
                        return images
                    for path in paths:
                        if not 1024 <= path.stat().st_size <= 16*1024**2:
                            continue
                        strip = recover(path,start,visible_only=True)
                        if strip:
                            meta = strip["metadata"]
                            meta.update(pipeline=pipeline,cadu_blocks=frames,vcid5_blocks=vcid5,trial=trial)
                            width = meta["lrpt_strip"]["width"]
                            log.info("LRPT %s recovered strip %d x 8",trial,width)
                            if best is None or width > best["metadata"]["lrpt_strip"]["width"]:
                                best = strip
            except (subprocess.CalledProcessError,subprocess.TimeoutExpired,OSError,ValueError) as exc:
                log.warning("SatDump %s %s failed: %s",pipeline,trial,exc)
                if trial != "narrow":
                    errors.append(str(exc))
        if best:
            return [best]
        if errors:
            raise RuntimeError("SatDump pipeline failed: " + "; ".join(errors))
        context["_no_output"] = "Meteor CADU without supported image" if any(counts.values()) else "Meteor no CADU"
        return []


class RadioMode(ChannelDecoder):

    def _recover_lora(self, iq, rate, start, context):
        from datetime import datetime, timedelta
        from app.lora_recovery import recover

        packets = recover(
            iq=iq,
            rate=rate,
            frequency=context["frequency_hz"],
            norad_id=context.get("norad_id"),
            budget_seconds=90,
        )

        messages = []

        for packet in packets:
            if packet.get("crc_valid") is not True:
                continue

            payload = bytes.fromhex(packet["payload_hex"])

            if not 1 <= len(payload) <= 255:
                continue

            sf = packet["sf"]
            captured_at = start
            burst_seconds = packet.get("burst_seconds")
            if burst_seconds is not None:
                base = (
                    start if isinstance(start, datetime)
                    else datetime.fromisoformat(
                        str(start).replace("Z", "+00:00")
                    )
                )
                captured_at = (
                    base + timedelta(seconds=float(burst_seconds))
                ).isoformat()

            messages.append({
                "message_type": "lora_frame",
                "captured_at": captured_at,
                "payload_hex": payload.hex(),
                "message_content": (
                    f"LoRa SF{sf}, {len(payload)} bytes"
                ),
                "metadata": {
                    **packet,
                    "crc_valid": True,
                    "length": len(payload),
                    "decoder_approach": "recovery",
                    "timestamp_estimated": burst_seconds is not None,
                },
            })

        return messages

    def process(self, iq, rate, start, context):
        from app.radio_modes import decode

        if context["protocol"] == "LORA":
            import json, sys
            import os
            from app.lora_scan import ScanLimit

            log = logging.getLogger(__name__)
            primary_error = None

            try:
                result = subprocess.run(
                    [sys.executable, "-m", "app.lora_scan",
                     str(iq.resolve()), str(rate),
                     str(start), str(context["frequency_hz"])],
                    cwd=Path(__file__).resolve().parents[1],
                    capture_output=True,
                    timeout=55, check=True, text=True)

                messages = json.loads(result.stdout)

            except subprocess.TimeoutExpired as exc:
                primary_error = ScanLimit("LoRa worker timed out")
                messages = []

            except subprocess.CalledProcessError as exc:
                if exc.returncode != 42:
                    raise RuntimeError(
                        "LoRa worker failed: " + exc.stderr[-500:]
                    ) from exc

                primary_error = ScanLimit(
                    "LoRa candidate budget exhausted"
                )
                messages = []

            if not messages:
                recovery_ready = (
                    Path(
                        "/opt/ground-station-decoders/gr-lora-ready"
                    ).is_file()
                    or bool(os.environ.get(
                        "GS_LORA_RECOVERY_PYTHON"
                    ))
                )

                if recovery_ready and iq.is_file():
                    log.info(
                        "LoRa primary produced no packets; "
                        "starting recovery"
                    )

                    messages = self._recover_lora(
                        iq, rate, start, context
                    )

                    if messages:
                        context["_fallback_engine"] = "lora_recovery"
                        context.pop("_no_output", None)

                        log.info(
                            "LoRa recovery accepted %d packets",
                            len(messages),
                        )

                if not messages:
                    if primary_error is not None:
                        raise primary_error

                    return []

            from app.ssdv import extend
            from app.frame_tools import enrich

            enrich(messages, None, context["norad_id"])
            extend(messages, context, start)

            return messages

        from app.science_priority import EQSL_IDS

        options = {}
        if context["protocol"] == "CW" and context.get("norad_id") in EQSL_IDS:
            options["cw_fallback"] = True
        messages = decode(
            context["protocol"], iq, rate,
            start, context["frequency_hz"], **options
        )

        if context["protocol"] == "CW":
            from app.cw_telemetry import enrich_messages

            return enrich_messages(
                messages, context.get("norad_id")
            )

        return messages



def register_special(registry, doppler_at=None, *, audio_review_enabled=False):
    from app.extra_radio import register_extra
    register_extra(registry, doppler_at, audio_review_enabled=audio_review_enabled)
    from app.science_beacon import register_science_beacon
    register_science_beacon(registry, doppler_at)

    from app.radio_modes import available
    for protocol, modulation in (("LORA", "LORA"), ("CW", "CW"), ("SSTV", "FM")):
        ready = available(protocol)
        registry.register(DecoderDefinition(
            protocol.lower(), protocols={protocol}, modulations={modulation},
            data_formats={protocol,"SSDV"} if protocol=="LORA" else {protocol}, available=ready,
            decoder=RadioMode(doppler_at=doppler_at) if ready else None,
            metadata={"version": "1"}))

    ready = Path("/usr/bin/satdump").is_file()
    registry.register(DecoderDefinition(
        "satdump", protocols={"LRPT"}, modulations={"OQPSK"}, data_formats={"LRPT"},
        supported_norad_ids={57166, 59051}, available=ready,
        decoder=Meteor(doppler_at=doppler_at) if ready else None,
        metadata={"version": "1"}))
