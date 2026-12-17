"""Run under system GNU Radio. Only the tagged output reports CRC validity."""
import json
import sys
from pathlib import Path


def checked_payloads(data, tags):
    for offset, fields in tags:
        length = fields.get("pay_len")
        if (fields.get("crc_valid") is True and fields.get("crc")==1
                and type(length) is int and 1<=length<=255 and 0<=offset<=len(data)-length):
            yield data[offset:offset+length]


def main():
    import pmt
    import gnuradio
    for folder in Path("/opt/ground-station-decoders/gr").glob("**/gnuradio/lora_sdr"):
        if (folder/"__init__.py").exists():
            gnuradio.__path__.insert(0,str(folder.parent))
    from gnuradio import gr, blocks,lora_sdr
    if sys.argv[1:] == ["--check"]:
        lora_sdr.lora_sdr_lora_rx(center_freq=436100000,sf=7,print_rx=[False,False])
        print("gr-lora_sdr OK")
        return
    src, output, freq, sf = sys.argv[1:]
    tb = gr.top_block()
    rx = lora_sdr.lora_sdr_lora_rx(center_freq=int(float(freq)),bw=125000,samp_rate=250000,
            sf=int(sf),sync_word=[0x12],impl_head=False,has_crc=True,print_rx=[False,False])
    sink = blocks.vector_sink_b()
    tb.connect(blocks.file_source(gr.sizeof_gr_complex,src,False),rx,sink)
    tb.run()
    tags = [(t.offset,pmt.to_python(t.value)) for t in sink.tags()
            if pmt.symbol_to_string(t.key)=="frame_info"]
    valid = checked_payloads(bytes(sink.data()),tags)
    Path(output).write_text(json.dumps([p.hex() for p in valid]))


if __name__=="__main__":
    main()
