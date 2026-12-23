"""Configurable GNU Radio LoRa recovery worker."""

import json
import sys
from pathlib import Path


def checked_payloads(data, tags):
    for offset, fields in tags:
        if not isinstance(fields, dict):
            continue

        length = fields.get("pay_len")

        if (
            fields.get("crc_valid") is True
            and fields.get("crc") == 1
            and type(length) is int
            and 1 <= length <= 255
            and 0 <= offset <= len(data) - length
        ):
            yield data[offset:offset + length]


def main():
    import pmt
    import gnuradio

    roots = [
        Path("/opt/ground-station-decoders/gr"),
        Path.home() / ".local/gr-lora-sdr",
    ]

    for root in roots:
        if not root.is_dir():
            continue

        for folder in root.glob("**/gnuradio/lora_sdr"):
            if (folder / "__init__.py").exists():
                gnuradio.__path__.insert(
                    0, str(folder.parent)
                )

    from gnuradio import gr, blocks, lora_sdr

    src, output, freq, sf, ldro, sync, soft = sys.argv[1:]

    tb = gr.top_block()

    rx = lora_sdr.lora_sdr_lora_rx(
        center_freq=int(float(freq)),
        bw=125000,
        samp_rate=250000,
        sf=int(sf),
        sync_word=[int(sync, 0)],
        impl_head=False,
        has_crc=True,
        ldro_mode=int(ldro),
        soft_decoding=bool(int(soft)),
        print_rx=[False, False],
    )

    sink = blocks.vector_sink_b()

    tb.connect(
        blocks.file_source(
            gr.sizeof_gr_complex, src, False
        ),
        rx,
        sink,
    )

    tb.run()

    tags = [
        (int(tag.offset), pmt.to_python(tag.value))
        for tag in sink.tags()
        if pmt.symbol_to_string(tag.key) == "frame_info"
    ]

    packets = list(
        checked_payloads(bytes(sink.data()), tags)
    )

    Path(output).write_text(
        json.dumps([packet.hex() for packet in packets])
    )


if __name__ == "__main__":
    main()
