import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app.radio_modes import decode


class Chain(unittest.TestCase):
    def test_continuous_retry(self):
        with tempfile.TemporaryDirectory() as root:
            p = Path(root) / 'samples'
            p.write_bytes(bytes(8000 * 2 * 121))
            with (patch('app.cw_continuous.recover_continuous', return_value=None) as cw,
                  patch('app.cw_recovery.recover') as short,
                  patch('app.radio_modes.importlib.util.find_spec', return_value=True),
                  patch('app.cw_deepcw.recover_deepcw') as deep):
                args = ('CW', p, 8000, 'now', 437175000)
                import numpy as np
                for empty in (None, ({"text": " "}, None)):
                    deep.return_value = empty
                    self.assertEqual(decode(*args), [])
                    cw.assert_called_once()
                    cw.reset_mock()
                deep.return_value = ({"text": "CQ TEST"}, np.ones(8000, dtype="i2"))
                self.assertEqual(decode(*args)[0]["message_content"], "CQ TEST")
                cw.assert_not_called()
                short.assert_not_called()


class Profiles(unittest.TestCase):
    def test_packets(self):
        from app.eqsl import packets
        w = 'WS0243C3276AS2621X1802Y2211Z2457'
        fields = packets(68797, 437200000, w)[0]['fields']
        self.assertEqual(fields['uptime_minutes'], 243)
        self.assertEqual(fields['battery_v'], 3.999)
        self.assertFalse(packets(68797, 437200000, w.replace('3276','4096')))
        m = 'JJ2YXF MAGNARO T 7C647C01000002AA AD00AE110020'
        self.assertEqual(packets(68798, 145850000, m)[0]['fields']['battery_v'], 7.36)
        self.assertFalse(packets(68798, 436325000, m))
        self.assertFalse(packets(68798, 145850000, m[:-1]))

    def test_profiles(self):
        from app.decoder_context import build_decoder_contexts
        def profiles(n, f, mode):
            tx = dict(norad_id=n, satellite_name="test", frequency_type="exact",
                      low_hz=f, high_hz=f, mode=mode)
            return [(c["protocol"], c["modulation"]) for c in
                    build_decoder_contexts(dict(transmitters=[tx,tx]))]
        self.assertEqual(profiles(39444,145935000,"1k2 BPSK SSB"),
                         [("SATYAML.AO-40 FEC","DBPSK")])
        self.assertEqual(profiles(68793,436830000,"CW"),[])
        self.assertEqual(profiles(68798,145850000,"CW AFSK AX.25"),
                         [("CW","CW"), ("AX25","AFSK")])

    def test_burst_validation(self):
        from app.eqsl import candidate
        msg = dict(norad_id=68798, frequency_hz=145850000)
        parts = [dict(start_seconds=50,text='JJ2YXF MAGXROAT 03'),
                 dict(start_seconds=110,text='JJ2YXF MAGNAROAT 02')]
        r = dict(frequency_hz=145850000, bursts=parts,
                 tracking_method='nominal_bursts',text=' '.join(b['text'] for b in parts))
        self.assertTrue(candidate(msg,r))
        self.assertFalse(candidate(dict(msg,frequency_hz=436325000),r))
        parts[1]['start_seconds']=51
        self.assertFalse(candidate(msg,r))


class Publisher(unittest.TestCase):
    def test_auto_and_batch_recheck(self):
        from app import database
        from app.message_verification import enrich_message
        from app.public_publish import PublicationQueue
        from test_cw_deepcw_publication import make_message
        with tempfile.TemporaryDirectory() as root:
            db = Path(root) / 'test.db'
            with patch.object(database, 'DATABASE_PATH', db):
                database.initialize_database()
                queue = PublicationQueue(db)
                queue.enroll_new()
                database.create_capture_session(dict(
                    start_at="2026-12-26T03:21:00Z", end_at="2026-12-26T03:28:00Z",
                    center_frequency_hz=145850000, low_hz=145840000,
                    high_hz=145860000, bandwidth_hz=20000, capture_mode='live',
                ), 'example')
                text = 'JJ2YXF MAGXROAT 03 JJ2YXF MAGNAROAT 02'
                msg = make_message(text, 68798)
                msg.update(frequency_hz=145850000, satellite_name='MAGNARO-II',
                           capture_session_key='example', captured_at='2026-12-26T03:22:37Z',
                           decoder_version='1', modulation='CW')
                database.save_message(enrich_message(msg))
                queue.enroll_new()
                batch = queue.next_batch(100)
                self.assertIsNotNone(batch)
                item, = queue.messages(batch['id'])
                self.assertEqual(item['decoded_message'], text)
                self.assertEqual(item['verification']['review_status'], 'unverified')
                self.assertNotIn('telemetry', item)


class WindowBoundaries(unittest.TestCase):
    def test_only_adjacent_overlapping_payloads_collapsed(self):
        from app.iq_window_decoder import decode_windows
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / 'raw'
            path.write_bytes(bytes(2600))
            rec = dict(iq_file_path=str(path), file_size_bytes=2600,
                       metadata=dict(sample_format='ci8_interleaved', sample_rate_hz=10,
                                     started_at='2026-12-25T00:00:00+00:00'))
            ctx = dict(norad_id=39444, protocol='SATYAML.AO-40 FEC')
            starts = []
            def run(chunks, ctx):
                start = ctx['iq_recording']['decode_window']['start_sample']
                starts.append(start)
                count = len(b''.join(chunks)) // 2
                return ([dict(payload_hex='ABCD')] +
                        ([dict(payload_hex='F00D')] if start <= 580 and start+count >= 620 else []))
            result = decode_windows(run, rec, ctx, 'gr-satellites')
            self.assertEqual(starts, [0,540,1080])
            self.assertEqual([m['payload_hex'] for m in result], ['ABCD','F00D','ABCD'])


class BurstRecovery(unittest.TestCase):
    def test_isolated_transmissions_and_blank_pass(self):
        import numpy as np
        from app.cw_bursts import recover_bursts
        iq = np.zeros(8000*46, dtype='complex64')
        with patch('app.cw_bursts.decode_audio') as run:
            self.assertIsNone(recover_bursts(iq, 8000, 68798, 145850000))
            run.assert_not_called()
            rng = np.random.default_rng(42)
            iq += rng.normal(size=len(iq)) + 1j*rng.normal(size=len(iq))
            for t in (2,32):
                iq[t*8000:(t+4)*8000] += 4*np.exp(2j*np.pi*10*np.arange(32000)/8000)
            run.return_value = 'JJ2YXF MAGNAROAT 02'
            recovery, audio = recover_bursts(iq, 8000, 68798, 145850000)
            self.assertEqual(len(recovery['bursts']),2)
            self.assertFalse(recovery['verified'])
            self.assertEqual(len(audio), len(iq))

class FsiTest(unittest.TestCase):
    def test_numeric_fields_and_publication(self):
        from app.message_verification import classify
        from app.cw_telemetry import enrich_messages
        from test_cw_deepcw_publication import make_message
        a = '0 JS1YQU FSISAT 0 3.73V 0.35A 10.21D TTTEEEEEEEEE'
        b = '0 JS1YQUFSISAT0 3.72V -0.29A 8.85D TTTEEEEEEEE'
        def make(text, hz=437175000):
            return dict(make_message(text, 68792),frequency_hz=hz)
        m = make(a+' '+b)
        enrich_messages([m],68792,437175000)
        t = m['metadata']['cw_telemetry']
        self.assertEqual(t['packet_count'],2)
        self.assertFalse(t['verified'])
        self.assertEqual(t['packets'][1]['fields']['current_a'],-0.29)
        self.assertEqual(t['packets'][0]['fields']['raw_d'],'10.21')
        self.assertEqual(classify(m)['publication_status'],'morse_eligible')
        for bad in (make(a),make(a+' '+b,437200000),make(a+' '+b.replace('YQU','YQF')),
                    make(a+' '+b.replace('3.72','3R.72')),make(a+' '+b+'<b>')):
            self.assertEqual(classify(bad)['publication_status'],'technical_only')
        m['metadata']['verification']={'publication_status':'technical_only'}
        self.assertEqual(classify(m)['publication_status'],'technical_only')
