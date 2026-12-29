#!/usr/bin/env python3
"""usage: dropouts1ms.py AUDIO.wav ON0 ON1 -- 1 ms RMS windows more than 20 dB below the median between ON0 and ON1 s. Prints runs."""
import sys, wave, json, numpy as np
w = wave.open(sys.argv[1]); fs = 48000; a, b = float(sys.argv[2]), float(sys.argv[3]); W = 48
w.setpos(int(a * fs)); parts = []; left = int((b - a) * fs)
while left > 0:
    x = np.frombuffer(w.readframes(min(left, fs * 60)), '<i2').astype(np.float64); left -= len(x)
    m = len(x) // W * W; parts.append(10 * np.log10((x[:m].reshape(-1, W) ** 2).mean(axis=1) / 32768 ** 2 + 1e-14))
r = np.concatenate(parts); med = np.median(r); low = r < med - 20
runs = []; k = 0
while k < len(low):
    if low[k]:
        j = k
        while j < len(low) and low[j]: j += 1
        runs.append([round(a + k * 0.001, 3), j - k, round(float(r[k:j].min()), 1)]); k = j
    else: k += 1
print(json.dumps(dict(median_dbfs=round(float(med), 1), dropouts=len(runs), runs=runs[:40])))
