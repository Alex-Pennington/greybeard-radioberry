#!/usr/bin/env python3
"""usage: dropouts.py AUDIO.wav -- 10 ms RMS windows more than 20 dB below the median of the on-air part. Prints runs (start s, length ms, min dBFS)."""
import sys, wave, json, numpy as np
w = wave.open(sys.argv[1]); n = w.getnframes(); W = 480; out = []; levels = []
blk = 48000 * 60
pos = 0
while pos < n:
    x = np.frombuffer(w.readframes(blk), '<i2').astype(np.float64)
    m = len(x) // W * W; r = 10 * np.log10((x[:m].reshape(-1, W) ** 2).mean(axis=1) / 32768 ** 2 + 1e-14)
    levels.append(r); pos += len(x)
r = np.concatenate(levels)
on = r > (np.median(r) - 10)              # windows near the signal level
i0, i1 = np.argmax(on), len(on) - np.argmax(on[::-1])   # first and last on-air window
med = np.median(r[i0:i1]); low = r[i0:i1] < med - 20
runs = []; k = 0
while k < len(low):
    if low[k]:
        j = k
        while j < len(low) and low[j]: j += 1
        runs.append(dict(start_s=round((i0 + k) * 0.01, 2), ms=(j - k) * 10, min_dbfs=round(float(r[i0 + k:i0 + j].min()), 1)))
        k = j
    else: k += 1
print(json.dumps(dict(file=sys.argv[1], on_air_s=[round(i0 * 0.01, 2), round(i1 * 0.01, 2)], median_dbfs=round(float(med), 1), dropouts=len(runs), runs=runs[:50])))
