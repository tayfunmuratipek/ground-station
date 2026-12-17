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
        chunks = self._prepare_channel(recording, meta, iq_chunks, context["frequency_hz"],
                                       channel_profile(context))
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
            return self.process(iq, meta["sample_rate_hz"], raw["started_at"], context)


class Meteor(ChannelDecoder):
    def process(self, iq, rate, start, context):
        out = iq.parent / "out"
        errors = []
        log = logging.getLogger(__name__)
        for suffix in ("", "_80k"):
            pipeline = "meteor_m2-x_lrpt" + suffix
            try:
                with tempfile.TemporaryFile(dir=iq.parent) as diagnostics:
                    subprocess.run(["/usr/bin/satdump", pipeline, "baseband", str(iq), str(out),
                                    "--samplerate", str(rate), "--baseband_format", "s8",
                                    "--rs_usecheck", "true", "--fill_missing", "false"],
                                   cwd=iq.parent, stdout=diagnostics, stderr=subprocess.STDOUT,
                                   check=True, timeout=600)
                    diagnostics.seek(max(0, diagnostics.tell()-1500))
                    log.info("SatDump %s tail %r", pipeline, diagnostics.read())
                frames = sum(f.stat().st_size // 1024 for f in out.rglob("*.cadu")
                             if f.is_file() and not f.is_symlink())
                images = collect(out / "MSU-MR", start, weather=True) if frames else []
                log.info("SatDump %s CADU blocks=%d images=%d", pipeline, frames, len(images))
                for image in images:
                    image["metadata"].update(pipeline=pipeline, cadu_blocks=frames)
                if images:
                    return images
                context["_no_output"] = ("Meteor CADU without supported image" if frames else
                                         context.get("_no_output", "Meteor no CADU"))
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                errors.append(str(exc))
                log.warning("SatDump %s failed: %s", pipeline, exc)
            finally:
                shutil.rmtree(out, ignore_errors=True)
        if errors:
            raise RuntimeError("SatDump pipeline failed: " + "; ".join(errors))
        return []


class RadioMode(ChannelDecoder):
    def process(self, iq, rate, start, context):
        from app.radio_modes import decode
        if context["protocol"] == "LORA":
            import json, sys
            from app.lora_scan import ScanLimit
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "app.lora_scan", str(iq.resolve()), str(rate),
                     str(start), str(context["frequency_hz"])],
                    cwd=Path(__file__).resolve().parents[1], capture_output=True,
                    timeout=55, check=True, text=True)
            except subprocess.TimeoutExpired as exc:
                raise ScanLimit("LoRa worker timed out") from exc
            except subprocess.CalledProcessError as exc:
                if exc.returncode == 42:
                    raise ScanLimit("LoRa candidate budget exhausted") from exc
                raise RuntimeError("LoRa worker failed: " + exc.stderr[-500:]) from exc
            messages = json.loads(result.stdout)
            if messages == []:
                return []
            from app.ssdv import extend
            from app.frame_tools import enrich
            enrich(messages,None,context["norad_id"])
            extend(messages,context,start)
            return messages
        return decode(context["protocol"], iq, rate, start, context["frequency_hz"])


def register_special(registry, doppler_at=None):
    from app.extra_radio import register_extra
    register_extra(registry, doppler_at)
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
