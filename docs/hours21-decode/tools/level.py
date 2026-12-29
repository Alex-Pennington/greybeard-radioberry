#!/usr/bin/env python3
"""usage: level.py AUDIO.wav T0 T1 -- per-second RMS (dBFS) in 600-3000 Hz (signal) and 3100-3400 Hz (out of band), and peak."""
import sys, wave, numpy as np
w = wave.open(sys.argv[1]); fs = w.getframerate(); t0, t1 = float(sys.argv[2]), float(sys.argv[3])
w.setpos(int(t0 * fs)); x = np.frombuffer(w.readframes(int((t1 - t0) * fs)), '<i2').astype(float) / 32768
for k in range(int(t1 - t0)):
    s = x[k * fs:(k + 1) * fs]; S = np.abs(np.fft.rfft(s * np.hanning(len(s)))) ** 2; f = np.fft.rfftfreq(len(s), 1 / fs)
    band = lambda a, b: 10 * np.log10(S[(f >= a) & (f < b)].mean() + 1e-30)
    print(f'{t0 + k:8.0f} rms {20*np.log10(np.sqrt((s**2).mean())+1e-12):6.1f} dBFS  peak {20*np.log10(np.abs(s).max()+1e-12):6.1f}  sig/bin {band(600,3000):6.1f}  oob/bin {band(3100,3400):6.1f}  diff {band(600,3000)-band(3100,3400):5.1f} dB')
