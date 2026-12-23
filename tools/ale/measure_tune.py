#!/usr/bin/env python3
"""Measure the tuning delay through rb_ale_radio.py: retune onto and off a steady carrier (WWV) and time the change.

Usage: measure_tune.py CONF CARRIER_HZ. The delay runs from the "set" to the arrival of audio from the new frequency.
"""
import os
import socket
import subprocess
import sys
import time

import numpy as np

conf, carrier = sys.argv[1], int(sys.argv[2])
HERE = os.path.dirname(os.path.abspath(__file__))
path = os.path.abspath("measure.sock")
p = subprocess.Popen([sys.executable, HERE + "/rb_ale_radio.py", "serve", "--data-file", conf, "--port", path],
                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
print(p.stdout.readline().strip())
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(path)
W = 240                                                      # 5 ms
ref = np.exp(-2j * np.pi * 1000 * np.arange(W) / 48000)


def listen(seconds):
    """[(arrival, 1 kHz level per 5 ms)]"""
    out, raw, end = [], b"", time.monotonic() + seconds
    while time.monotonic() < end:
        raw += s.recv(65536)
        t = time.monotonic()
        n = len(raw) // 2 // W
        x = np.frombuffer(raw[:n * W * 2], "<i2").reshape(n, W)
        raw = raw[n * W * 2:]
        out += [(t - (n - 1 - i) * W / 48000, abs((b * ref).mean())) for i, b in enumerate(x)]
    return out


def go(hz):
    t = time.monotonic()
    p.stdin.write(f"set {hz}\n")
    a = p.stdout.readline().strip()
    if a != f"ok {hz}":
        sys.exit(a)
    return t, time.monotonic() - t


on, off = carrier - 1000, carrier - 250_000
go(on)
listen(1)
hi = np.median([v for _, v in listen(1)])
go(off)
listen(1)
lo = np.median([v for _, v in listen(1)])
print(f"carrier {20 * np.log10(hi / lo):.0f} dB above the other frequency")
delays, answers = [], []
for k in range(50):
    want_on = k % 2 == 0
    t, a = go(on if want_on else off)
    answers.append(a * 1e3)
    v = listen(0.35)
    mid = np.sqrt(hi * lo)
    wrong = [at for at, x in v if (x < mid) == want_on]
    delays.append((max(wrong) - t) * 1e3 if wrong else 0)
p.stdin.write("quit\n")
p.wait(5)
for name, d in (("answer", answers), ("last old audio", delays)):
    print(f"{name}: p50 {np.percentile(d, 50):.1f} p95 {np.percentile(d, 95):.1f} max {max(d):.1f} ms")
