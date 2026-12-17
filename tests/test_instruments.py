import json
import unittest
from app.telemetry_fields import measurements
from app.public_export import public_telemetry
from app.transmitter_match import match
from app.decoder_context import build_decoder_contexts


class Instruments(unittest.TestCase):
    def test_science_and_health(self):
        obj = dict(eps=dict(battery_voltage_mv=3820, solar_current_ma=[10,20]),
                   gps=dict(latitude_deg=23.,longitude_deg=-25.),uptime=100,
                   experiment=dict(sensor=[dict(temp_c=20.5),dict(flux=42)]),
                   status=dict(healthy=True), experiment_token=2, gps_station=42,
                   experiment_notes='private', invalid_temp=float('nan'))
        values=dict(measurements(obj))
        self.assertEqual(len(values),9)
        self.assertEqual(values['eps.solar_current_ma.1'],20)
        self.assertNotIn('experiment_token',values)
        self.assertFalse(dict(measurements({'gps':{'latitude_deg':91}})))
        meta=json.dumps(dict(satellite_measurements={**values,'private':12}))
        result=public_telemetry(dict(decoder='gr-satellites',protocol='AX25',metadata=meta))
        self.assertEqual(result,dict(type='satellite_measurements',**values))

    def test_unavailable_subsystem(self):
        self.assertEqual(dict(measurements(dict(valid=dict(eps=False),eps=dict(voltage=10)))),
                         {'valid.eps':False})

    def test_aausat(self):
        tx=dict(frequency=437425000,modulation='FSK',baudrate=2400,framing='AAUSAT-4')
        ctx,=build_decoder_contexts(dict(transmitters=[dict(tx,source='gr_satellites',
            low_hz=437425000,high_hz=437425000,frequency_type='exact',satellite_name='AAUSAT-4',norad_id=41460)]))
        self.assertEqual(match(dict(norad=41460,transmitters={'a':tx}),437425000,
                         [ctx['protocol']],['FSK'],2400),('a',2400))
