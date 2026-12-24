#!/usr/bin/env python3
"""Write the test files for the first steps in docs/RB_PLAY.md: 5 s and 50 s of a 1000 Hz tone.

They are WAV files (48000 Hz, mono, 16 bits), so they need no sidecar. rb_play.py sends them as upper sideband:
one carrier, 1000 Hz above the set frequency. Uses no radio.
"""
import argparse
import os
import wave

import numpy as np

RATE, HZ, PEAK = 48000, 1000, 0.5
FADE = 960                      # samples, 20 ms at each end: no click, and no overshoot in the player's filter


def write_tone(path, seconds):
    n = seconds * RATE
    x = PEAK * np.sin(2 * np.pi * HZ / RATE * np.arange(n))
    ramp = np.sin(np.pi / 2 * np.arange(FADE) / FADE) ** 2
    x[:FADE] *= ramp
    x[-FADE:] *= ramp[::-1]
    with wave.open(path, "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(np.rint(x * 32767).astype("<i2").tobytes())


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("folder", help="where to write tone_5s.wav and tone_50s.wav; made if it is not there")
    folder = p.parse_args().folder
    os.makedirs(folder, exist_ok=True)
    for seconds in (5, 50):
        path = os.path.join(folder, f"tone_{seconds}s.wav")
        write_tone(path, seconds)
        print(path)


if __name__ == "__main__":
    main()
