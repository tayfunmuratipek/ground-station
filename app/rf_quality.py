"""Conservative screening for already Doppler-centered signed IQ."""
import numpy as np


def screen(path, rate, baud):
    raw = np.memmap(path, dtype="<i2", mode="r").reshape(-1, 2)
    if len(raw) < rate:
        return "uncertain"
    # Never suppress the primary decoder for weak signals. Only classify the
    # fallback as quiet if every 20 ms window looks like flat in-band noise.
    width = rate//50
    quiet = True
    constant = True
    for start in range(0,len(raw),50*width):
        block = raw[start:start+50*width]
        if np.any(block != raw[0]):
            constant = False
        if not quiet and not constant:
            return "activity"
        if baud not in (1200,9600):
            quiet = False
            continue
        if not constant:
            if len(block)%width:
                block = raw[len(raw)-((len(block)+width-1)//width)*width:]
            x = (block[:,0].astype(np.float32)+1j*block[:,1]).reshape(-1,width)
            power = np.abs(np.fft.fft(x,axis=1))**2
            hz = np.abs(np.fft.fftfreq(width,1/rate))
            center = power[:,hz<=(4500 if baud==1200 else 8500)]
            side = power[:, (hz>=9500)&(hz<=11500)]
            if (not side.size or np.any(center.mean(1)>2*side.mean(1))
                    or np.any(center.max(1)>22*side.mean(1))):
                quiet = False
    return "constant" if constant else ("quiet" if quiet else "activity")
