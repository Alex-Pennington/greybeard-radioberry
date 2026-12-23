#!/usr/bin/env python3
"""Receive-only sweep of 1.8 to 30 MHz: noise floor per 1 MHz and the strongest signals.

Uses rb_rx.Receiver, so every packet passes its transmit check. Levels are dBFS at the given gain.
"""
import argparse
import io
import json

import numpy as np

import rb_rx

N = 4096


def spectrum(freq, rate, gain, seconds, port):
    rx = rb_rx.Receiver(port, freq, rate, gain)
    buf = io.BytesIO()
    try:
        rx.record(buf, seconds)
    finally:
        rx.stop()
        rx.sock.close()
    x = np.frombuffer(buf.getvalue(), "<i4").reshape(-1, 2)[rate // 20:] / rb_rx.FULL_SCALE
    z = x[:, 0] - 1j * x[:, 1]                       # the stream is mirrored
    k, w = len(z) // N, np.hanning(N)
    p = np.mean(np.abs(np.fft.fft(z[:k * N].reshape(k, N) * w, axis=1)) ** 2, axis=0) / np.sum(w) ** 2
    return freq + np.fft.fftfreq(N, 1 / rate), p, rx


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--start", type=float, default=1.8e6)
    a.add_argument("--stop", type=float, default=30e6)
    a.add_argument("--rate", type=int, default=192000)
    a.add_argument("--gain", type=int, default=20)
    a.add_argument("--seconds", type=float, default=0.25)
    a.add_argument("--port", type=int, default=1024)
    a.add_argument("--out", required=True, help="JSON results")
    a = a.parse_args()
    span = a.rate * 0.85
    f_all, p_all, gaps, clipped = [], [], 0, 0
    f = a.start + span / 2
    while f - span / 2 < a.stop:
        fr, p, rx = spectrum(int(f), a.rate, a.gain, a.seconds, a.port)
        keep = (np.abs(fr - f) <= span / 2) & (np.abs(fr - f) > 3 * a.rate / N)
        f_all.append(fr[keep])
        p_all.append(p[keep])
        gaps, clipped = gaps + rx.gaps, clipped + rx.clipped
        f += span
    fr, p = np.concatenate(f_all), np.concatenate(p_all)
    o = np.argsort(fr)
    fr, db = fr[o], 10 * np.log10(p[o])
    enbw = 10 * np.log10(1.5 * a.rate / N)
    floor = {int(m): round(float(np.median(db[(fr >= m * 1e6) & (fr < (m + 1) * 1e6)]) - enbw), 1)
             for m in range(int(a.start // 1e6), int(np.ceil(a.stop / 1e6))) if ((fr >= m * 1e6) & (fr < (m + 1) * 1e6)).any()}
    peaks, d = [], db.copy()
    for _ in range(25):
        i = int(np.argmax(d))
        peaks.append([round(float(fr[i])), round(float(db[i]), 1)])
        d[np.abs(fr - fr[i]) < 5000] = -999
    r = {"gain_db": a.gain, "rate": a.rate, "gaps": gaps, "clipped": clipped,
         "floor_dbfs_per_hz_by_mhz": floor, "strongest_hz_dbfs": peaks}
    with open(a.out, "w") as fh:
        json.dump(r, fh, indent=1)
    np.savez_compressed(a.out + ".npz", f=fr, db=db)
    print(json.dumps(r))


if __name__ == "__main__":
    main()
