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
TRIALS = ((0, 0.7), (-750, 0.9), (-750, 0.7), (-1500, 0.7), (-375, 0.7))


def extract(src, path, offset, sample_rate=2_000_000):
    import numpy as np
    from scipy import signal
    fs = int(sample_rate)
    if fs == 1_024_000:
        # Keep the downstream trial format at 250 kS/s. Align overlapping
        # chunks to the 125/512 rational resampling grid.
        raw = np.memmap(src, dtype='i1', mode='r').reshape(-1, 2)
        with path.open('xb') as f:
            for i in range(0, len(raw), fs):
                j = max(0, i-2048)
                stop = min(len(raw), i+fs+2048)
                x = raw[j:stop].astype('f').view('F').ravel()
                phase = (offset/fs * (j+np.arange(len(x), dtype='d'))) % 1
                x *= np.exp(-2j*np.pi*phase).astype('F')
                y = signal.resample_poly(x, 125, 512)
                first = (i-j)*125//512
                count = (min(fs, len(raw)-i)*125+511)//512
                y = y[first:first+count]
                np.clip(np.rint(y.view('f')*2), -128, 127).astype('i1').tofile(f)
        return
    if fs != 2_000_000:
        raise ValueError("Unsupported LRPT capture rate")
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


def detect(path):
    """Find at most four persistent narrow tones on the 250 kS/s channel."""
    import numpy as np
    from scipy import ndimage, signal
    raw=np.memmap(path,dtype='i1',mode='r').reshape(-1,2)
    n=32768
    points=np.linspace(0,len(raw)-n,512,dtype=int)
    window=np.hanning(n).astype('f')
    spectra=np.empty((len(points),n),'f')
    for i,ix in enumerate(points):
        x=raw[ix:ix+n].astype('f').view('F').ravel()
        spectra[i]=10*np.log10(abs(np.fft.fftshift(np.fft.fft(x*window)))**2+1e-10)
    med=np.median(spectra,axis=0)
    bg=ndimage.median_filter(med,201)
    diff=med-bg
    peaks=signal.find_peaks(diff,height=8,prominence=6,distance=10)[0]
    return [float((k-n//2)*250000/n) for k in sorted(peaks,key=lambda k:-diff[k])
            if abs((k-n//2)*250000/n)<55000 and (spectra[:,k]>bg[k]+6).mean()>=.5][:4]

def shift(src, target, offset, peaks=()):
    import numpy as np
    from scipy import signal
    width = 80
    rate=250000
    z=np.exp(2j*np.pi*np.array(peaks)/rate)
    sections=np.array([[1,-v,0,1,-np.exp(-np.pi*width/rate)*v,0] for v in z])
    state=np.zeros((len(z),2),'D')
    osc=np.tile(np.exp((-2j*np.pi*offset/rate)*np.arange(rate)).astype('F'),4)
    with src.open('rb') as f,target.open('wb') as out:
        while data:=f.read(8*rate):
            x=np.frombuffer(data,'i1').astype('f').view('F')/128
            if len(z):x,state=signal.sosfilt(sections,x,zi=state)
            (x.astype('F')*osc[:len(x)]).tofile(out)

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


DIRECT_PLL_VALUES = (0.002, 0.0015, 0.001, 0.003)


def supplement_raw(src, work, offset, pool, seconds, deadline, counts, sample_rate=2_000_000):
    """Merge protected direct IQ trials with different PLL bandwidths."""

    for index, pll in enumerate(DIRECT_PLL_VALUES):
        remaining = deadline - time.monotonic()

        # Leave time for product generation and fallback.
        if remaining < 30:
            counts["lrpt_budget_reached"] = 1
            break

        label = f"direct_pll_{pll:g}"
        out = work / ("direct" if index == 0 else label)

        if out.exists():
            continue

        out.mkdir()

        cmd = [
            SATDUMP, "meteor_m2-x_lrpt", "baseband",
            str(src.resolve()), str(out.resolve()),
            "--samplerate", str(int(sample_rate)),
            "--baseband_format", "cs8",
            "--freq_shift", str(-int(offset)),
            "--dc_block", "true",
            "--pll_bw", str(pll),
            "--rrc_alpha", "0.5",
            "--rs_usecheck", "true",
            "--fill_missing", "false",
        ]

        try:
            subprocess.run(
                cmd,
                cwd=out,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
                timeout=min(600, remaining - 25),
                check=True,
            )

            paths = sorted(out.glob("*.cadu"))
            trial = {}

            for path in paths:
                ingest(trial, path)

            count = len(ordered(trial, seconds))
            added = add_trial(pool, paths, seconds)

            counts[label + "_blocks"] = count
            counts[label + "_added"] = added

            if index == 0:
                counts["cadu_direct"] = count
                counts["direct_added"] = added

        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            counts["lrpt_trial_errors"] = (
                counts.get("lrpt_trial_errors", 0) + 1
            )
            LOG.warning("Direct LRPT trial %s failed: %s", pll, exc)


def add_trial(pool, paths, seconds):
    """A bad extra decode must never invalidate a usable control."""
    candidate = pool.copy()
    for path in paths:
        ingest(candidate, path)
    if any(v is not None and candidate[k] is None for k, v in pool.items()):
        return 0
    before = len(ordered(pool, seconds))
    added = len(ordered(candidate, seconds)) - before
    if added > 0:
        pool.update(candidate)
        return added
    return 0


def run_trials(ch, cf, work, pool, seconds, deadline, counts, direct=None):
    # Reuse the same converted file when only the pulse filter changes.
    prepared = None
    tones = ()
    trials = [(hz, alpha, False) for hz, alpha in TRIALS]
    # The 19 Dec weak recording responded to tone rejection, while 72357
    # only worked without it. Never filter the original control.
    for hz, alpha, filtered in trials:
        if time.monotonic() + 20 >= deadline:
            counts['lrpt_budget_reached'] = 1
            break
        if hz == -375 and not pool:
            continue
        label = ('notch' if filtered else 'plain') + f'_{abs(hz)}_{round(alpha*10)}'
        with tempfile.TemporaryDirectory(dir=work) as tmp:
            out = Path(tmp)/'out'
            try:
                if prepared != (hz, filtered):
                    prepared = None
                    shift(ch, cf, hz, tones if filtered else ())
                    prepared = (hz, filtered)
                remaining = deadline - time.monotonic()
                if remaining < 1:
                    counts['lrpt_budget_reached'] = 1
                    break
                invoke(cf, out, min(150, remaining), alpha)
                counts[label] = add_trial(pool, out.glob('*.cadu'), seconds)
            except (subprocess.SubprocessError, OSError, ValueError) as exc:
                LOG.warning('LRPT trial %s failed: %s', label, exc)
                counts['lrpt_trial_errors'] = counts.get('lrpt_trial_errors', 0) + 1
        # Give direct decoding a protected slot after the untouched control.
        if hz == 0 and direct is not None:
            direct()
        if not filtered and hz == -1500 and len(pool) < seconds:
            tones = detect(ch)
            counts['notch_tones'] = len(tones)
            if tones:
                trials.extend([(-750, 0.7, True), (-1500, 0.7, True)])


def full_rows(path):
    """Longest run with nonzero samples in all 14 MSU-MR tiles per 8 rows."""
    import numpy as np
    from PIL import Image
    with Image.open(path) as image:
        if image.width != 1568 or image.height > 16384:
            return 0
        data = np.asarray(image)
    n = len(data) // 8
    if not n:
        return 0
    complete = data[:n*8].reshape(n, 8, 14, -1).any(axis=(1,3)).all(axis=1)
    boundaries = np.flatnonzero(~np.r_[False, complete, False])
    return int(max(np.diff(boundaries)-1)*8)


def attempt(recording, raw, context, counts, provider=None):
    if (context.get('protocol') != 'LRPT' or float(context['frequency_hz']) not in (137900000,137100000)
            or raw['sample_rate_hz'] not in (1_024_000, 2_000_000) or raw.get('sample_format') != 'ci8_interleaved'
            or not recording.get('iq_file_path')):
        return []
    offset = float(context["frequency_hz"]) - float(raw['center_frequency_hz'])
    size = recording['file_size_bytes']
    if (abs(offset)+100000 >= raw['sample_rate_hz']/2 or offset%6250 or size%2 or not 4000000 <= size <= 3200000000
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
    deadline = time.monotonic()+2700
    with tempfile.TemporaryDirectory(dir=SCRATCH, prefix='gs-lrpt-') as name:
        work = Path(name)
        ch, cf = work/'channel.s8', work/'input.cf32'
        seconds = size / (2 * raw['sample_rate_hz'])

        # Reserve part of the existing budget for legacy recovery.
        direct_deadline = min(
            deadline - 180,
            time.monotonic() + 2500,
        )

        # Prioritize the original IQ before expensive channel extraction.
        try:
            supplement_raw(
                src, work, offset, pool, seconds,
                direct_deadline, counts, raw['sample_rate_hz'],
            )
        except (OSError, ValueError) as exc:
            LOG.warning("Direct LRPT trials unavailable: %s", exc)

        # Preserve the existing recovery path within the remaining budget.
        if deadline - time.monotonic() > 60:
            try:
                extract(src, ch, offset, raw['sample_rate_hz'])

                def tracked():
                    if ch.is_file():
                        tracked_trial(
                            ch, cf, work, raw,
                            context["frequency_hz"],
                            provider, seconds, pool,
                            counts, deadline,
                        )

                run_trials(
                    ch, cf, work, pool, seconds,
                    deadline, counts, tracked,
                )

            except (OSError, ValueError) as exc:
                LOG.warning(
                    "LRPT channel trials unavailable: %s", exc
                )
        else:
            counts["lrpt_budget_reached"] = 1

        frames = ordered(pool, size/(2*raw['sample_rate_hz']))
        if not frames:
            return []
        span = (int.from_bytes(frames[-1][6:9],'big')-int.from_bytes(frames[0][6:9],'big')) % 2**24 + 1
        counts['vcid5_gaps'] = span-len(frames)
        counts['cadu_merged'] = len(frames)
        counts['cadu_conflicts'] = sum(v is None for v in pool.values())
        merged = work/'merged.cadu'
        with merged.open('xb') as f:
            f.writelines(frames)
        invoke(merged, work/'merged', 120)
        directory = work/'merged'/'MSU-MR'
        from app.meteor_media import collect_meteor

        products = collect_meteor(
            directory,
            raw['started_at'],
            vcid5_blocks=len(frames),
            norad_id=context.get('norad_id'),
        )
        for channel in range(1, 7):
            image = directory / f'MSU-MR-{channel}.png'
            if image.is_file() and not image.is_symlink():
                try:
                    counts[f'full_rows_{channel}'] = full_rows(image)
                except (OSError, ValueError) as exc:
                    LOG.warning('LRPT row measurement skipped: %s', exc)
        if not products:
            # The combined stream can complete a packet split across trials.
            # Keep the strip as a fallback while ordinary trials seek a full scan.
            from app.lrpt_strips import recover
            strip = recover(merged, raw['started_at'], visible_only=True)
            if strip:
                products.append(strip)
                counts['merged_strip_width'] = strip['metadata']['lrpt_strip']['width']
        for item in products:
            item['metadata'].update(pipeline='meteor_m2-x_lrpt',trial='merged',cadu_blocks=len(frames),vcid5_blocks=len(frames))
        LOG.info('LRPT merge %s images=%s', counts, len(products))
        return products


def tracked_trial(channel, target, work, raw, frequency, provider, seconds, pool, counts, deadline):
    """Integrate Doppler at 1 Hz, interpolate continuous phase at millisecond knots."""
    from datetime import datetime, timedelta
    from app.iq_channelizer import DopplerTrack
    import numpy as np
    if not provider or deadline-time.monotonic() < 30:
        return
    try:
        start = datetime.fromisoformat(raw['started_at'])
        track = DopplerTrack([[t, provider(raw['norad_id'], frequency, start+timedelta(seconds=t))['doppler_shift_hz']]
                              for t in [*range(int(np.ceil(seconds))), seconds]])
        with channel.open('rb') as src, target.open('wb') as out:
            offset = 0
            while chunk := src.read(500000):
                if time.monotonic() >= deadline:
                    return
                samples = np.frombuffer(chunk, 'i1').astype('f').view('F')/128
                knots = np.arange(0,len(samples)+250,250)
                cycles = track.phase_cycles(np.minimum((offset+knots)/250000,seconds))
                phase = np.interp(np.arange(len(samples)), knots, cycles)
                (samples*np.exp(-2j*np.pi*phase)).astype('F').tofile(out)
                offset += len(samples)
        if deadline-time.monotonic() > 5:
            directory = work/'tracked'
            invoke(target, directory, min(150,deadline-time.monotonic()), .7)
            counts['tracked_added'] = add_trial(pool, directory.glob('*.cadu'), seconds)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, ArithmeticError, subprocess.SubprocessError) as exc:
        LOG.warning('Supplementary Doppler trial skipped: %s', exc)
