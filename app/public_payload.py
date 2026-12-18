"""Satellite-independent public telemetry frame policy and historical supplements."""
import argparse
import re
from pathlib import Path


def approved_payload(row):
    import json
    if (row['decoder'], row['protocol']) == ('orbcomm', 'ORBCOMM'):
        from app.orbcomm_decoder import orbit_fields
        from app.public_export import public_orbcomm_telemetry
        try:
            value = row['payload_hex']
            if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{48}', value):
                return None
            frame = bytes.fromhex(value)
            if sum(frame) % 256 or sum(b * (24-i) for i, b in enumerate(frame)) % 256:
                return None
            fields = orbit_fields(frame)
            telemetry = public_orbcomm_telemetry(row)
            if fields and telemetry and all(fields.get(k) == v for k, v in telemetry.items()):
                return value.upper()
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            pass
        return None
    # Numeric APRS telemetry only: exclude free-text suffixes and arbitrary KISS frames.
    if row['protocol'] == 'AX25' and row['decoder'] in ('gr-satellites', 'direwolf'):
        from app.ax25_telemetry import information, numeric_telemetry
        from app.public_export import public_telemetry
        try:
            value = row['payload_hex']
            if not isinstance(value, str) or not re.fullmatch(r'(?:[0-9a-fA-F]{2}){1,512}', value):
                return None
            info = information(bytes.fromhex(value))
            if info and re.fullmatch(rb'\x03\xf0T#[0-9]{3}(?:,[0-9]{3}){5},[01]{8}[\r\n]*', info):
                fields = numeric_telemetry(info)
                if fields and fields == public_telemetry(row):
                    return value.upper()
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            pass
        return None
    # Recognize the reviewed TinyGS frame family regardless of satellite ID.
    if (row['decoder'], row['protocol']) != ('lora', 'LORA'):
        return None
    try:
        meta = json.loads(row['metadata'] or '{}')
        value = row['payload_hex']
        if (meta.get('crc_valid') is True and meta.get('bandwidth_hz') == 125000
                and type(meta.get('sf')) is int and 7 <= meta['sf'] <= 12
                and type(meta.get('length')) is int and 6 <= meta['length'] <= 255
                and isinstance(value, str) and len(value) == 2 * meta['length']
                and re.fullmatch(r'[0-9a-fA-F]+', value)
                and value.upper().startswith('54494E594753')):
            return value.upper()
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        pass
    return None


def supplement(db, public, message_id):
    from app.public_export import read_messages, public_message, write_json
    from app.public_publish import load_index, page_messages
    row, = read_messages(db, [message_id], include_payload=True)
    payload = approved_payload(row)
    if payload is None:
        raise ValueError('Raw payload is outside the approved policy')
    expected = public_message(row, False)
    archive = public / 'messages'
    index = load_index((archive / 'index.json').read_bytes())
    matches = [m for path in index if path.startswith(expected['received_at'][:10] + '/')
               for m in page_messages(path, (archive / path).read_bytes())
               if m['id'] == expected['id']]
    if len(matches) != 1 or any(matches[0].get(k) != expected.get(k) for k in
                               ('satellite', 'received_at', 'frequency_hz', 'decoder_name', 'protocol', 'crc_valid', 'packet_length_bytes')):
        raise ValueError('Indexed public message does not match local reception')
    target = public / 'payloads' / f'msg-{message_id}.json'
    target.parent.mkdir(exist_ok=True)
    write_json(target, {'id': expected['id'], 'received_at': expected['received_at'], 'payload_hex': payload})
    return target


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db', type=Path, required=True)
    parser.add_argument('--public', type=Path, required=True)
    parser.add_argument('message_id', type=int)
    args = parser.parse_args()
    print(supplement(args.db, args.public, args.message_id))
