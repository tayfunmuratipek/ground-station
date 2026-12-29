import unittest
from app.decoder_context import build_decoder_contexts
from app.signal_profiles import channel_profile


class Reception(unittest.TestCase):
    def test_miman(self):
        tx = dict(norad_id=52900, satellite_name='MIMAN', low_hz=436500000,
                  high_hz=436500000, frequency_type='exact', modulation='FSK',
                  framing='AX100 ASM+Golay')
        ctx, = build_decoder_contexts({'transmitters':[tx,dict(tx,baudrate=2400)]})
        self.assertEqual(ctx['symbol_rate'],2400)
        self.assertEqual(channel_profile(dict(ctx,symbol_rate=None)),(40000,96000,1000))
        self.assertIsNone(channel_profile(dict(ctx,symbol_rate=None,norad_id=1)))

    def test_waveform(self):
        from app.transmitter_match import match
        tx = dict(frequency=437485000, modulation='FSK', baudrate=9600, framing='AX.25 G3RUH')
        p = dict(norad=52897,transmitters={'a':tx})
        def choose(rate=None, mod='FSK', protocol='AX25'):
            return match(p,437485000,[protocol],[mod],rate)
        self.assertEqual(choose(),('a',9600))
        self.assertIsNone(choose(1200))
        self.assertIsNone(choose(mod='BPSK'))
        self.assertIsNone(choose(protocol='AX100'))
        p['transmitters']['b']=dict(tx,baudrate=19200)
        self.assertIsNone(choose())
        self.assertEqual(choose('19200'),('b',19200))

    def test_morse_read_but_not_public(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from app.radio_modes import decode
        from app.public_export import public_telemetry
        with tempfile.TemporaryDirectory() as root, \
                patch('app.cw_deepcw.recover_deepcw', return_value=None), \
                patch('app.cw_continuous.recover_continuous', return_value={
                    'text': 'TEST123', 'agreement_sufficient': True,
                }), \
                patch('app.cw_continuous.recovered_continuous_audio',
                      return_value=__import__('numpy').zeros(16000, dtype='int16')):
            iq=Path(root)/'raw'
            iq.write_bytes(bytes(32000))
            result, = decode('CW',iq,8000,'now',437000000)
            self.assertEqual(result['decode_status'],'decoded')
            self.assertFalse(result['metadata']['verified'])
            self.assertIsNone(public_telemetry(dict(decoder='cw',protocol='CW',metadata='{"verified":false}')))

    def test_short_impulse_and_dropout(self):
        import numpy as np
        from app.radio_modes import cw_text, MORSE
        codes={v:k for k,v in MORSE.items()}
        key='000'.join('0'.join('1' if c=='.' else '111' for c in codes[x]) for x in 'TEST123')
        raw=np.zeros((len(key)*800,2),dtype=np.int8)
        raw[:,0]=np.repeat([60*int(x) for x in key],800)
        raw[2700:2780,0]=60
        raw[800:880,0]=0
        self.assertEqual(cw_text(raw,8000),'TEST123')

    def test_lrpt_whole_pass(self):
        from app.capture_segment_planner import CaptureSegmentPlanner
        session=dict(center_frequency_hz=137100000,low_hz=137000000,high_hz=137200000,
                     bandwidth_hz=200000,start_at='2026-12-18T03:40:06Z',end_at='2026-12-18T03:50:25Z')
        plan=CaptureSegmentPlanner().plan_segments
        self.assertEqual(len(plan(session)['segments']),11)
        segment, = plan(dict(session,continuous_lrpt=True))['segments']
        self.assertEqual(segment['duration_seconds'],619)

    def test_lrpt_fallback_and_nested_image(self):
        import subprocess, tempfile
        from pathlib import Path
        from unittest.mock import patch
        from PIL import Image
        from app.special_decoders import Meteor
        from tests.test_lrpt_strips import cadu

        def satdump(cmd, **kwargs):
            if cmd[1].endswith('lrpt'):
                # Simulate the standard pipeline failing before the 80k retry.
                raise subprocess.CalledProcessError(1, cmd)
            out = Path(cmd[4])
            folder = out / 'MSU-MR'
            (folder / 'composites').mkdir(parents=True)
            (out / 'frames.cadu').write_bytes(cadu(1, 0, b''))
            scan = Image.new("L", (1568, 8), 70)
            scan.paste(130, (0, 0, 112, 8))
            scan.save(folder / 'MSU-MR-2.png')
            scan.save(folder / 'composites' / 'MSU-MR-3.png')

        with tempfile.TemporaryDirectory() as root, patch('subprocess.run', side_effect=satdump):
            result, = Meteor().process(Path(root)/'iq', 240000, 'now', {})
            meta = result['metadata']
            self.assertEqual(meta['trial'], '80k')
            self.assertEqual(meta['cadu_blocks'], 1)
            self.assertEqual(meta['vcid5_blocks'], 1)
            self.assertEqual(meta['image_product']['channel'], 2)

    def test_lrpt_rejects_empty_cadu_even_with_native_scan(self):
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        from PIL import Image
        from app.special_decoders import Meteor

        def satdump(cmd, **kwargs):
            out = Path(cmd[4])
            (out / 'MSU-MR').mkdir(parents=True)
            (out / 'frames.cadu').write_bytes(bytes(1024))
            scan = Image.new("L", (1568, 8), 70)
            scan.paste(130, (0, 0, 112, 8))
            scan.save(out / 'MSU-MR' / 'MSU-MR-2.png')

        with tempfile.TemporaryDirectory() as root, patch('subprocess.run', side_effect=satdump):
            self.assertEqual(Meteor().process(Path(root)/'iq', 240000, 'now', {}), [])

    def test_lrpt_reservation(self):
        from datetime import datetime, timezone, timedelta
        from unittest.mock import patch, Mock
        from app.runtime_planner import RuntimePlanner
        now=datetime(2026,12,17,tzinfo=timezone.utc)
        def task(n,hz,rise):
            return dict(norad_id=n,task_key=str(n),satellite_name='test',center_frequency_hz=hz,
                        low_hz=hz,high_hz=hz,modes=[],max_elevation_deg=50,
                        rise_at=(now+timedelta(seconds=rise)).isoformat(),
                        set_at=(now+timedelta(seconds=620)).isoformat(),
                        transmitters=[dict(frequency_type='exact',low_hz=hz,high_hz=hz,mode='CW')])
        weather=task(59051,137100000,100)
        planner=RuntimePlanner(live_backlog=lambda:0,decoder_registry=Mock())
        planner.lrpt={'59051:137100000'}
        self.assertFalse(planner._has_compatible_decoder(task(57166,137100000,0)))
        self.assertFalse(planner._has_compatible_decoder(task(59051,137900000,0)))
        with patch('app.runtime_planner.get_active_capture_task_keys',return_value=set()), patch(
            'app.runtime_planner.get_listening_tasks_in_window',return_value=[task(1,435000000,0),weather]):
            self.assertEqual(planner.build_plan(now)['session']['duration_seconds'],40)
            self.assertTrue(planner.build_plan(now+timedelta(seconds=90))['session']['continuous_lrpt'])

    def test_cubebug_dispatch_depends_on_installation(self):
        from app.decoder_context import installed_contexts
        from app.decoder_registry import DecoderDefinition, DecoderRegistry
        registry=DecoderRegistry()
        tx=dict(frequency=437445000,modulation='FSK',baudrate=9600,framing='AX.25 G3RUH')
        profile=dict(norad=39440,transmitters={'fsk':tx})
        registry.register(DecoderDefinition('gr-satellites',fallback=True,available=True,
            decoder=lambda *args: [],waveforms={39440:profile}))
        ctx=dict(norad_id=39440,frequency_hz=437445000,protocol='AX25',modulation='FSK',
                 symbol_rate=None,data_formats=[])
        contexts=[ctx,dict(ctx,modulation='AFSK',symbol_rate=1200)]
        result, = installed_contexts(contexts,registry)
        self.assertEqual(result['symbol_rate'],9600)
        profile['transmitters']['afsk']=dict(tx,modulation='AFSK',baudrate=1200,framing='AX.25')
        self.assertEqual(len(installed_contexts(contexts,registry)),2)

    def test_rejection_diagnostics(self):
        from app.gr_satellites_decoder import GrSatellitesDecoder
        from app.public_journal import reason
        from unittest.mock import patch
        gs=GrSatellitesDecoder()
        def fake(**kwargs):
            kwargs['kiss_path'].write_bytes(b'\xc0\x00XX\xc0\x01ZZ\xc0\x00\xc0')
        ctx=dict(protocol='AX25',modulation='FSK',iq_recording=dict(file_size_bytes=100,
            metadata=dict(norad_id=52900,satellite_name='test',started_at='2026-12-17T00:00:00Z',
                 sample_format='ci8_interleaved',sample_rate_hz=240000,center_frequency_hz=436450000)))
        with patch.object(gs,'_run_gr_satellites',side_effect=fake):
            self.assertEqual(gs.decode([bytes(100)],ctx),[])
        self.assertEqual(ctx['_frame_counts'],dict(kiss=1,control=1,empty=1,samples=50,
                         accepted=0,ax25_rejected=1))
        self.assertIn("Invalid AX.25",reason(ctx['_no_output']))
