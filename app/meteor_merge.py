"""Supplement the tracked LRPT path for wideband 137.9 MHz captures."""
import logging
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from app.live_media import collect

SATDUMP = '/usr/bin/satdump'
SCRATCH = '/var/tmp'
LOG = logging.getLogger(__name__)
# Static offsets relative to the extracted channel. Keep the unshifted
# recording as a control. These trials share a single, bounded scratch file.
TRIALS = ((0, 0.7), (-750, 0.9), (-1500, 0.7))


def extract(src, path, offset):
    import numpy as np
    from scipy import signal
    fs = 2_000_000
    raw = np.memmap(src, dtype='i1', mode='r').reshape(-1, 2)
    taps = signal.firwin(129, 60000, fs=fs, window=('kaiser', 8)).astype('f')
    osc = np.exp(-2j*np.pi*offset*np.arange(320)/fs).astype('F')
    with path.open('xb') as f:
        for i in range(0, len(raw), fs):
            j = max(0, i-64)
            x = raw[j:i+fs+64].astype('f').view('F').ravel()
            x *= np.tile(np.roll(osc, -j % 320), len(x)//320+1)[:len(x)]
            start = (i-j+64)//8
            y = signal.upfirdn(taps, x, down=8)[start:start+min(250000, (len(raw)-i+7)//8)]
            np.clip(np.rint(y.view('f')*2), -128, 127).astype('i1').tofile(f)


def shift(src, target, offset):
    import numpy as np
    rate = 250000
    osc = np.tile(np.exp((-2j*np.pi*offset/rate)*np.arange(rate)).astype('F'), 4)
    with src.open('rb') as f, target.open('wb') as out:
        while data := f.read(8*rate):
            x = np.frombuffer(data,'i1').astype('f').view('F')/128
            (x*osc[:len(x)]).tofile(out)


def ingest(pool, path):
    counters = set()
    if path.is_symlink() or path.stat().st_size > 16*1024**2:
        return 0
    with path.open('rb') as f:
        while len(frame := f.read(1024)) == 1024:
            if frame[:4] != bytes.fromhex('1acffc1d') or frame[4] >> 6 != 1 or frame[5]&63 != 5:
                continue
            key = (frame[4:6], int.from_bytes(frame[6:9], 'big'))
            counters.add(key)
            previous = pool.setdefault(key, frame)
            if previous is not None and previous[:896] != frame[:896]:
                pool[key] = None  # conflicting payloads stay excluded
    return len(counters)


def ordered(pool, seconds):
    if len({sc for sc, _ in pool}) != 1:
        return []
    frames = {k:v for (_, k), v in pool.items() if v is not None}
    if not frames:
        return []
    ref = next(iter(frames))
    def distance(k):
        return (k-ref+2**23)%2**24-2**23
    keys = sorted(frames, key=distance)
    if distance(keys[-1])-distance(keys[0]) > seconds*12+16:
        return []
    return [frames[k] for k in keys]


def invoke(source, out, timeout, alpha=None):
    cmd = [SATDUMP, 'meteor_m2-x_lrpt', 'baseband' if alpha else 'cadu',
           str(source), str(out), '--fill_missing', 'false']
    if alpha:
        cmd += ['--samplerate','250000','--baseband_format','cf32',
                '--pll_bw','0.0015','--rrc_alpha',str(alpha),'--rs_usecheck','true']
    out.mkdir()
    with tempfile.TemporaryFile(dir=out.parent) as log:
        subprocess.run(cmd, cwd=out, stdout=log, stderr=subprocess.STDOUT,
                       timeout=timeout, check=True)


def supplement_raw(src, work, offset, pool, seconds, deadline, counts):
    """Let SatDump do the initial downconversion on the original signed IQ."""
    remaining = deadline - time.monotonic()
    if remaining < 20:
        return
    out = work/'direct'
    out.mkdir()
    cmd = [SATDUMP, 'meteor_m2-x_lrpt', 'baseband', str(src.resolve()), str(out.resolve()),
           '--samplerate', '2000000', '--baseband_format', 'cs8',
           '--freq_shift', str(-int(offset)), '--dc_block', 'true',
           '--rs_usecheck', 'true', '--fill_missing', 'false']
    candidate = pool.copy()
    try:
        subprocess.run(cmd, cwd=out, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                       timeout=min(150, remaining), check=True)
        counts['cadu_direct'] = sum(ingest(candidate, path) for path in out.glob('*.cadu'))
    except (OSError, subprocess.SubprocessError) as exc:
        LOG.warning('Direct LRPT trial unavailable: %s', exc)
        return
    # Ignore an inconsistent supplementary trial without damaging the control.
    if any(v is not None and candidate[k] is None for k, v in pool.items()):
        counts['direct_rejected'] = 1
        return
    if len(ordered(candidate, seconds)) > len(ordered(pool, seconds)):
        counts['direct_added'] = len(candidate) - len(pool)
        pool.update(candidate)


def attempt(recording, raw, context, counts):
    if (context.get('protocol') != 'LRPT' or float(context['frequency_hz']) != 137900000
            or raw['sample_rate_hz'] != 2000000 or raw.get('sample_format') != 'ci8_interleaved'
            or not recording.get('iq_file_path')):
        return []
    offset = 137900000 - float(raw['center_frequency_hz'])
    size = recording['file_size_bytes']
    if (abs(offset)>900000 or offset%6250 or size%2 or not 4000000 <= size <= 3200000000
            or shutil.disk_usage(SCRATCH).free < size*0.625+2**30):
        return []
    src = Path(recording['iq_file_path'])
    if src.stat().st_size != size:
        return []
    # Sample signed I/Q rails throughout the pass, without another full read.
    import numpy as np
    raw_iq = np.memmap(src, dtype=np.int8, mode="r")
    levels = []
    for pos in np.linspace(0, size-32768, 64, dtype=int):
        values = raw_iq[pos:pos+32768]
        levels.append(np.mean((values == -128) | (values == 127)))
    counts["rail_ppm"] = round(float(np.mean(levels))*1e6)
    counts["peak_rail_ppm"] = round(float(max(levels))*1e6)
    if raw.get("requested_gain_db") is not None:
        counts["gain_tenths_db"] = round(float(raw["requested_gain_db"])*10)
    del values, raw_iq
    pool = {}
    deadline = time.monotonic()+360
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='gs-lrpt-') as name:
        work = Path(name)
        ch, cf = work/'channel.s8', work/'input.cf32'
        extract(src, ch, offset)
        for hz, alpha in TRIALS:
            if time.monotonic()+20 >= deadline:
                break
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                out = Path(tmp)/'out'
                shift(ch, cf, hz)
                try:
                    invoke(cf, out, max(1,min(150,deadline-time.monotonic())), alpha)
                except (subprocess.SubprocessError,OSError) as exc:
                    LOG.warning('LRPT trial %s failed: %s', hz, exc)
                    break
                n = sum(ingest(pool,p) for p in out.glob('*.cadu') if p.is_file())
                counts['vcid5_'+str(hz)] = n
                if not pool and hz == -750:
                    break
        supplement_raw(src, work, offset, pool, size/4000000, deadline, counts)
        frames = ordered(pool, size/4000000)
        if not frames:
            return []
        counts['cadu_merged'] = len(frames)
        counts['cadu_conflicts'] = sum(v is None for v in pool.values())
        merged = work/'merged.cadu'
        with merged.open('xb') as f:
            f.writelines(frames)
        invoke(merged, work/'merged', 120)
        products = collect(work/'merged'/'MSU-MR', raw['started_at'], weather=True)
        for item in products:
            item['metadata'].update(pipeline='meteor_m2-x_lrpt',trial='merged',cadu_blocks=len(frames))
        LOG.info('LRPT merge %s images=%s', counts, len(products))
        return products
