"""Recover contiguous MSU-MR strips from SatDump's RS-checked Meteor CADU output."""
import base64
import hashlib
import io
import struct
import zlib
from functools import lru_cache


def uint(b):
    return int.from_bytes(b, 'big')


@lru_cache(maxsize=100)
def template(quality):
    from PIL import Image
    out = io.BytesIO()
    Image.new('L', (112, 8)).save(out, 'JPEG', quality=quality, optimize=False)
    jpeg = out.getvalue()
    tables = {}
    pos = 2
    while jpeg[pos:pos+2] != b'\xff\xda':
        size = uint(jpeg[pos+2:pos+4])
        if jpeg[pos+1] == 196:
            data = jpeg[pos+4:pos+2+size]
            codes, code, index = {}, 0, 17
            for width, n in enumerate(data[1:17], 1):
                for _ in range(n):
                    codes[width, code] = data[index]
                    code += 1
                    index += 1
                code *= 2
            tables[data[0]] = codes
        pos += 2 + size
    return jpeg[:pos+2+uint(jpeg[pos+2:pos+4])], tables


def decode_scan(scan, quality, partial):
    """Count complete 8x8 blocks before handing bytes to libjpeg. Never pad missing pixels."""
    from PIL import Image
    header, tables = template(quality)
    bits = ''.join(format(v,'08b') for v in scan)
    i = end = blocks = 0

    def symbol(table):
        nonlocal i
        code = 0
        for width in range(1,17):
            code = 2*code + int(bits[i])
            i += 1
            if (width,code) in tables[table]:
                return tables[table][width,code]
        raise ValueError('bad Huffman code')

    try:
        for _ in range(14):
            n = symbol(0)
            i += n
            k = 1
            while k < 64:
                a = symbol(16)
                if a == 0:
                    break
                k += 1 + (a >> 4)
                i += a & 15
                if k > 64:
                    raise ValueError('bad coefficient run')
            if i > len(bits):
                break
            end = i
            blocks += 1
    except IndexError:
        pass
    if not blocks or (not partial and (blocks != 14 or len(bits)-end > 16 or '0' in bits[end:])):
        return None
    width = 8*blocks
    pos = header.index(b'\xff\xc0') + 7
    entropy = scan[:(end+7)//8].replace(b'\xff', b'\xff\0')
    jpeg = header[:pos] + width.to_bytes(2,'big') + header[pos+2:] + entropy + b'\xff\xd9'
    with Image.open(io.BytesIO(jpeg)) as image:
        pixels = image.tobytes()
    return [pixels[i:i+width] for i in range(0,len(pixels),width)]


def packets(stream):
    def valid(frame):
        return (len(frame)==1024 and frame[:4]==bytes.fromhex('1acffc1d')
                and frame[4] >> 6 == 1 and frame[5]&63 == 5)
    frame = stream.read(1024)
    while frame:
        current, frame = frame, stream.read(1024)
        if not valid(current):
            continue
        p = uint(current[12:14]) & 2047
        buf = current[14:896]
        if (valid(frame) and current[4:6]==frame[4:6]
                and (uint(frame[6:9])-uint(current[6:9]))%2**24 == 1):
            pointer = uint(frame[12:14]) & 2047
            if pointer < 882 or pointer==2047:
                buf += frame[14:14+min(pointer,882)]
        while p < 882 and p+6 <= len(buf):
            h = buf[p:p+6]
            size = uint(h[4:])+7
            apid = uint(h[:2]) & 2047
            d = buf[p+6:p+size]
            p += size
            if (h[0]!=8 or not 64<=apid<=69 or not 21<=size<=1770 or len(d)<=14
                    or d[8]%14 or d[8]>182 or d[9:13]!=b'\0\0\xff\xf0'
                    or not 1<=d[13]<=100):
                continue
            yield (current[4:6],apid,d[:8]),d[8]*8,d[13],d[14:],p>len(buf)


def png(rows):
    def chunk(key,data):
        return struct.pack('>I',len(data))+key+data+struct.pack('>I',zlib.crc32(key+data))
    header = struct.pack('>IIBBBBB',len(rows[0]),8,8,0,0,0,0)
    return (b'\x89PNG\r\n\x1a\n'+chunk(b'IHDR',header)
            +chunk(b'IDAT',zlib.compress(b''.join(b'\0'+r for r in rows)))+chunk(b'IEND',b''))


def recover(path, start, *, visible_only=False):
    """Return one widest strip. Never join separate channels, scan times or gaps."""
    tiles = {}
    with path.open('rb') as stream:
        for key,x,q,scan,partial in packets(stream):
            try:
                rows = decode_scan(scan,q,partial)
            except (OSError,ValueError):
                continue
            if rows:
                tiles.setdefault(key,{})[x] = rows
    best = None
    for (_,apid,clock),group in tiles.items():
        right = -1
        for x,part in sorted(group.items()):
            if right != x:
                left, rows, complete = x, [b'']*8, 0
            rows = [a+b for a,b in zip(rows,part)]
            right = x+len(part[0])
            complete += int(len(part[0])==112)
            if complete and (best is None or len(rows[0])>best[0]):
                if visible_only:
                    from app.live_media import native_scan
                    if not native_scan(png(rows), len(rows[0]), strip=True):
                        continue
                best = (len(rows[0]),apid,left,rows,clock)
    if not best:
        return None
    width,apid,left,rows,clock = best
    data = png(rows)
    return dict(captured_at=start,message_type='satellite_media',decode_status='decoded',
                message_content='Image '+hashlib.sha256(data).hexdigest(),
                metadata=dict(satellite_media=base64.b64encode(data).decode(),
                              lrpt_strip=dict(channel=apid-63,width=width,x=left,clock=clock.hex())))


def narrow(source, target, rate):
    """Second look at already Doppler-tracked IQ. Symmetric FIR, no timing shift."""
    import numpy as np
    # Retain baseband to about +/-55 kHz, reject distant interferers.
    half = 32
    n = np.arange(-half,half+1)
    taps = np.sinc(120000/rate*n) * np.hamming(len(n))
    taps = (taps/taps.sum()).astype(np.float32)
    previous = np.zeros(half,dtype=np.complex64)
    def read(f):
        raw = np.frombuffer(f.read(524288),dtype=np.int8).astype(np.float32)
        return raw.view(np.complex64)
    with source.open('rb') as src, target.open('xb') as dst:
        samples = read(src)
        while len(samples):
            following = read(src)
            pad = np.zeros(half,dtype=np.complex64)
            pad[:min(len(following),half)] = following[:half]
            joined = np.concatenate((previous,samples,pad))
            filtered = np.convolve(joined,taps,mode='valid')
            dst.write(np.clip(np.rint(filtered.view(np.float32)),-128,127).astype(np.int8).tobytes())
            previous = joined[-2*half:-half]
            samples = following
