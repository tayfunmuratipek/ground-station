import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import zlib

import numpy as np
from app import extra_radio, ssdv
from app.gr_lora_worker import checked_payloads
from app.decoder_context import build_decoder_contexts
from app.decoder_registry import DecoderRegistry, DecoderDefinition
from app.public_export import public_telemetry


class ExtraRadio(unittest.TestCase):
    def test_audio_modes(self):
        for mode in ("FM","NFM","USB","LSB","SSB","FM SSTV","LoRa SSDV","APRS"):
            tx = dict(norad_id=7, satellite_name="Radio", frequency_type="exact",
                      low_hz=145800000, high_hz=145800000, mode=mode)
            (row,) = build_decoder_contexts({"transmitters":[tx]})
            self.assertEqual(row["protocol"],{"FM SSTV":"SSTV","LoRa SSDV":"LORA","APRS":"AX25"}.get(mode,"AUDIO"))

    def test_match(self):
        r=DecoderRegistry()
        with patch("shutil.which",return_value="/bin/mock"):
            extra_radio.register_extra(r,None)
        for mod,rate,engine in [("AFSK",1200,"direwolf"),("AFSK",2400,"multimon-ng"),
                                ("FSK",9600,"direwolf"),("AFSK",9600,None),("FSK",None,None)]:
            found=r.find_compatible(["AX25"],[mod],symbol_rate=rate)
            self.assertEqual([d.name for d in found],[engine] if engine else [])
        r.register(DecoderDefinition("gr-satellites",fallback=True,available=True,
                                     decoder=lambda:[],waveforms={7:{"name":"test"}}))
        with patch("app.decoder_registry.match",return_value=("test",1200)):
            self.assertEqual([d.name for d in r.find_compatible(["AX25"],["AFSK"],symbol_rate=1200,
                                                                 norad_id=7)],["gr-satellites"])

    def test_lora_tags(self):
        tags=[(0,dict(crc=1,crc_valid=False,pay_len=3)),(3,dict(crc=1,crc_valid=True,pay_len=3)),
              (6,dict(crc=0,crc_valid=True,pay_len=3)),(8,dict(crc=1,crc_valid=True,pay_len=3))]
        self.assertEqual(list(checked_payloads(b"badYESbad",tags)),[b"YES"])

    def test_ssdv(self):
        for type_byte,n in [(102,220),(103,252)]:
            p=bytearray(256)
            p[:2]=bytes([85,type_byte])
            p[9:12]=bytes([1,1,4])
            p[n:n+4]=zlib.crc32(p[1:n]).to_bytes(4,"big")
            self.assertEqual(ssdv.packet(bytes(p[1:])),bytes(p))
            self.assertTrue(ssdv.complete({0:p}))
            self.assertFalse(ssdv.complete({1:p}))
            p[20]=1
            self.assertIsNone(ssdv.packet(bytes(p)))

    def test_aprs_public_filter(self):
        data={"sequence":10,"channels":[1,2,3,4,5],"digital":"00110011"}
        for engine in ("direwolf","multimon-ng"):
            row=dict(protocol="AX25",decoder=engine,metadata=json.dumps({"aprs_telemetry":data}))
            self.assertEqual(public_telemetry(row)["sequence"],10)
            row.update(metadata='{"message_content":"text"}')
            self.assertIsNone(public_telemetry(row))


def test_audio_on_pi():
    rate=48000
    t=np.arange(rate)/rate
    def receive(phase,mode):
        raw=100*np.column_stack((np.cos(phase),np.sin(phase)))
        return extra_radio.audio(raw,rate,mode)[300:]
    upper=receive(2*np.pi*1000*t,"USB")
    lower=receive(2*np.pi*1000*t,"LSB")
    assert np.std(upper)>20*np.std(lower)
    for y in (upper,receive(-2*np.pi*1000*t,"LSB"),receive(2*np.sin(2*np.pi*1000*t),"FM")):
        assert abs(np.abs(np.fft.rfft(y)).argmax()*8000/len(y)-1000)<2


class LocalAPRS(unittest.TestCase):
    def test_sender_location(self):
        from app.ax25_telemetry import aprs_local
        pos=aprs_local(b"\x03\xf0!2830.00N/01530.00W>test")
        self.assertEqual(pos["aprs_reported_position"],[28.5,-15.5])
        self.assertNotIn("aprs_reported_position",aprs_local(b"\x03\xf0!9901.00N/01530.00W>test"))
        self.assertFalse(aprs_local(b"\x00\x00hello"))
