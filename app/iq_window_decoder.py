"""Execute bounded decoder windows over a continuous IQ recording."""

from app.iq_decode_windows import (
    plan_windows,
    read_window_chunks,
    window_recording,
)


def decode_windows(
    decoder,
    recording,
    context,
    decoder_name,
    *,
    chunk_size=None,
    read_full_recording=None,
):
    windows = plan_windows(
        recording,
        context["protocol"],
        decoder_name,
        overlap_seconds=0,
    )

    # Preserve the original decoder behavior for continuous
    # protocols and ordinary short recordings.
    if len(windows) == 1 and read_full_recording is not None:
        return decoder(read_full_recording(), context)

    messages = []
    diagnostics = []
    frame_counts = {}
    fallback_engines = set()

    for window in windows:
        current = window_recording(recording, window)

        local_context = {
            **context,
            "iq_recording": current,
        }

        for key in (
            "_frame_counts",
            "_fallback_engine",
            "_no_output",
        ):
            local_context.pop(key, None)

        options = {}

        if chunk_size is not None:
            options["chunk_size"] = chunk_size

        chunks = read_window_chunks(
            recording,
            window,
            **options,
        )

        try:
            decoded = decoder(chunks, local_context)

            if decoded is None:
                decoded = []
            elif isinstance(decoded, dict):
                decoded = [decoded]
            elif hasattr(decoded, "to_dict"):
                decoded = [decoded.to_dict()]
            else:
                decoded = list(decoded)

        finally:
            chunks.close()

        for message in decoded:
            if hasattr(message, "to_dict"):
                message = message.to_dict()

            if not isinstance(message, dict):
                raise TypeError(
                    "Decoder output must contain dictionaries"
                )

            messages.append({
                **message,
                "metadata": {
                    **message.get("metadata", {}),
                    "decode_window": current["decode_window"],
                },
            })

        counts = local_context.get("_frame_counts") or {}

        for key, value in counts.items():
            if isinstance(value, int) and not isinstance(value, bool):
                frame_counts[key] = (
                    frame_counts.get(key, 0) + value
                )

        fallback = local_context.get("_fallback_engine")

        if fallback:
            fallback_engines.add(str(fallback))

        diagnostics.append({
            "index": window.index,
            "start_seconds": window.start_seconds,
            "duration_seconds": window.duration_seconds,
            "messages": len(decoded),
            "frame_counts": counts,
            "no_output": local_context.get("_no_output"),
        })

    context["_frame_counts"] = {
        **frame_counts,
        "decode_window_count": len(windows),
        "decode_windows": diagnostics,
    }

    if fallback_engines:
        context["_fallback_engine"] = ",".join(
            sorted(fallback_engines)
        )

    if not messages:
        context["_no_output"] = (
            "No messages recovered from any decode window"
        )

    return messages
