"""Resolve a single installed SatYAML waveform before selecting a channel."""
from app.mode_normalizer import normalize_modes
from app.signal_profiles import channel_profile


def match(profile, frequency, protocols, modulations, rate):
    if not profile or not frequency or not protocols or not modulations:
        return None
    choices = {}
    for key, tx in profile['transmitters'].items():
        try:
            if float(tx['frequency']) != float(frequency):
                continue
            baud = float(tx['baudrate'])
            if rate is not None and float(rate) != baud:
                continue
            modes = normalize_modes([tx['modulation'], tx['framing']])
            protocol, = modes['protocols'] or ['SATYAML.'+tx['framing'].upper()]
            modulation, = modes['modulations']
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if modulation not in modulations or protocol not in protocols:
            continue
        ctx = dict(norad_id=int(profile['norad']), frequency_hz=float(frequency),
                   modulation=modulation, protocol=protocol, symbol_rate=baud)
        if channel_profile(ctx):
            choices.setdefault((baud, modulation, protocol, tx['framing']), (key, baud))
    return next(iter(choices.values())) if len(choices) == 1 else None
