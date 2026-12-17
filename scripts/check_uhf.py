"""Read-only, uncalibrated UHF channel contrast from the most recent retained IQ."""
import sqlite3
from pathlib import Path
import numpy as np


def contrast(path, rate, offset):
    # Compare +/-16 kHz (incl. Doppler) against two 16 kHz side bands.
    # Exclude center DC. Only narrowband tasks are suitable for this estimate.
    if abs(offset)+50000 >= rate/2:
        return None
    n = 2048
    bins = np.fft.fftfreq(n, 1/rate)
    distance = abs(bins-offset)
    useful = abs(bins)>500
    center = (distance<16000)&useful
    ref = (distance>34000)&(distance<50000)&useful
    levels = []
    with path.open("rb") as stream:
        length = stream.seek(0,2)//(2*n)
        for k in np.unique(np.linspace(0,length-8,80,dtype=int)):
            if k < 0:
                continue
            stream.seek(int(k)*n*2)
            raw = np.frombuffer(stream.read(16*n), np.int8).reshape(-1,2)
            if len(raw)!=8*n:
                continue
            x = (raw[:,0]+1j*raw[:,1]).reshape(8,n)
            power = np.mean(abs(np.fft.fft(x*np.hanning(n)))**2,axis=0)
            if power[ref].mean()>0:
                levels.append(10*np.log10(max(1e-12,power[center].mean()/power[ref].mean())))
    return np.percentile(levels,[50,95]).round(2) if levels else None


def main():
    db = sqlite3.connect("file:/var/lib/ground-station/database/groundstation.db?mode=ro",
                         uri=True, timeout=8)
    rows = db.execute("""
        SELECT DISTINCT s.id,j.norad_id,s.iq_file_path,s.sample_rate_hz,s.center_frequency_hz,
               json_extract(j.decode_context,'$.context.frequency_hz') AS hz
        FROM capture_segments s JOIN decode_jobs j ON j.capture_segment_id=s.id
        JOIN capture_sessions c ON c.session_key=s.capture_session_key
        WHERE json_extract(c.metadata,'$.capture_mode')='live' AND s.status='completed'
          AND s.iq_file_path IS NOT NULL AND hz BETWEEN 430e6 AND 440e6
          AND j.decoder_name IN ('cw','gr-satellites')
          AND coalesce(json_extract(j.decode_context,'$.symbol_rate'),0)<=9600
        ORDER BY s.id DESC LIMIT 16""").fetchall()
    db.close()
    print("UHF IQ | NORAD | MHz | kanal/komşu bant medyan ve p95 dB")
    measured = 0
    for segment,norad,path,rate,center,hz in rows:
        if not rate or not center:
            continue
        try:
            values = contrast(Path(path),rate,hz-center)
        except OSError:
            continue
        if values is not None:
            measured += 1
            print(segment,norad,hz/1e6,*values)
    if not measured:
        print("Uygun dar bant UHF ölçümü yok.")


if __name__ == "__main__":
    main()
