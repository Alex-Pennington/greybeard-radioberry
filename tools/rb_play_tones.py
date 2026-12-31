#!/usr/bin/env python3
"""Write the test files for the first steps in docs/RB_PLAY.md: 5 s and 50 s of a 1000 Hz tone.

They are WAV files (48000 Hz, mono, 16 bits), so they need no sidecar. rb_play.py sends them as upper sideband:
one carrier, 1000 Hz above the set frequency. With --hz or --seconds: one file of that tone and length. Uses no radio.
"""
import argparse
import os
import wave

import numpy as np

RATE, HZ, PEAK = 48000, 1000, 0.5
FADE = 960                      # samples, 20 ms at each end: no click, and no overshoot in the player's filter


BLOCK = 480000                  # samples written at a time, 10 s, so that an hour needs little memory


def write_tone(path, seconds, hz=HZ):
    n = seconds * RATE
    ramp = np.sin(np.pi / 2 * np.arange(FADE) / FADE) ** 2
    with wave.open(path, "wb") as w:
        w.setparams((1, 2, RATE, n, "NONE", ""))
        for at in range(0, n, BLOCK):
            k = np.arange(at, min(at + BLOCK, n))
            x = PEAK * np.sin(2 * np.pi * hz / RATE * k)
            head, tail = k < FADE, k >= n - FADE
            x[head] *= ramp[k[head]]
            x[tail] *= ramp[n - 1 - k[tail]]
            w.writeframes(np.rint(x * 32767).astype("<i2").tobytes())


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("folder", help="where to write tone_5s.wav and tone_50s.wav; made if it is not there")
    p.add_argument("--hz", type=int, help="write one file of this tone instead, tone_<S>s_<HZ>hz.wav (default 1000)")
    p.add_argument("--seconds", type=int, help="write one file of this length instead (default 50)")
    a = p.parse_args()
    if a.hz is not None and not 0 < a.hz < RATE // 2:
        p.error(f"--hz must be 1 to {RATE // 2 - 1}")
    if a.seconds is not None and not 1 <= a.seconds <= 3600:
        p.error("--seconds must be 1 to 3600")
    os.makedirs(a.folder, exist_ok=True)
    if a.hz is None and a.seconds is None:
        files = [(f"tone_{s}s.wav", s, HZ) for s in (5, 50)]
    else:
        seconds, hz = a.seconds or 50, a.hz or HZ
        files = [(f"tone_{seconds}s_{hz}hz.wav", seconds, hz)]
    for name, seconds, hz in files:
        path = os.path.join(a.folder, name)
        write_tone(path, seconds, hz)
        print(path)


if __name__ == "__main__":
    main()
