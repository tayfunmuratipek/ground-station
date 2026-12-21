"""Small CPU-only comparison before enabling the native channelizer."""
import time
import numpy as np
from app.iq_channelizer import IQChannelizer
from app.iq_fast import library

if library() is None:
    raise SystemExit("Native IQ library unavailable")
raw = np.random.default_rng(5502).integers(-128,128,2000000,dtype=np.int8).tobytes()
for mode, bw, factor in [('CW',2500,250),('FSK',40000,20),('LoRa',125000,8),
                         ('LRPT',150000,10),('CCSDS',38400,40)]:
    q = IQChannelizer(2000000, -180000, bw, factor, [[0,5000],[.5,4850]])
    results = []
    for convert in (q._fft_chunks, q.convert_chunks):
        start = time.process_time()
        data = b''.join(convert(raw[i:i+245760] for i in range(0,len(raw),245760)))
        results.append((time.process_time()-start,np.frombuffer(data,'i1').astype(float)))
    (old,a),(new,b)=results
    error=np.abs(a-b)
    print(mode, 'CPU ms',round(old*1000), '->', round(new*1000), 'speedup', round(old/new,2),
          'max error',error.max(),'mean error',round(error.mean(),5))
    if error.max()>1 or error.mean()>.01 or new>=old:
        raise SystemExit("IQ acceleration check failed. Keeping existing installation.")
