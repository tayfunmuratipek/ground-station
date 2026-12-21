"""Shared decoder registry construction."""

from pathlib import Path
from app.decoder_registry import DecoderRegistry
from app.orbcomm_decoder import register_orbcomm_decoder
from app.gr_satellites_decoder import register_gr_satellites_decoder


def build_decoder_registry(config, tracker, scratch_volume):
    sdr = config["sdr"]
    limits = config.get("storage_limits", {})
    decoder_registry = DecoderRegistry()
    from app.special_decoders import register_special
    audio_enabled = sdr.get("audio_review_enabled") is True
    register_special(decoder_registry, tracker.get_doppler, audio_review_enabled=audio_enabled)
    register_orbcomm_decoder(decoder_registry, doppler_at=tracker.get_doppler)
    register_gr_satellites_decoder(
        decoder_registry,
        doppler_at=tracker.get_doppler,
        timeout_seconds=120,
        scratch_dir=config["storage"].get(
            "decoder_scratch_dir", Path(config["storage"]["raw_dir"]).parent / "decoder-work",
        ),
        scratch_max_bytes=limits.get("scratch_max_bytes", 2 * 1024**3),
        scratch_min_free_bytes=limits.get("scratch_min_free_bytes", 512 * 1024**2),
        scratch_volume=scratch_volume,
        custom_profile_directory=(
            Path(__file__).resolve().parents[1] / "config" / "satyaml"
        ),
    )
    return decoder_registry
