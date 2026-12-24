#!/usr/bin/env python3
"""The 99-mode bench test without a radio: what the player would send, through a calculated cable and receiver.

    bench_sim.py run SET OUT [--snr-db 40]                    one recording of the whole set, and its schedule
    bench_sim.py sweep SET OUT --shard 0/8                    one segment per mode and signal-to-noise ratio
    bench_sim.py hour WAV OUT.wav                             one long file, as the receiver's audio, in little memory
    bench_sim.py levels RECORDING_PREFIX SCHEDULE             the signal-to-noise ratio of each burst of any recording

The samples are those that rb_play.py would put into its packets, its filter included. Then come a level change, a
frequency offset, a clock error and white noise. `run` feeds the result as I/Q with the SDRplay's offset to rx_record.py.
Signal-to-noise ratios are the burst's mean power against the noise in 3 kHz. docs/BENCH_99.md.
"""
import argparse
import datetime
import json
import math
import subprocess
import sys
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import rb_play  # noqa: E402

FS = 48000
OFFSET_HZ, CLOCK_PPM = 20.0, 50.0
DIAL = -10000                      # of the I/Q centre, as sdrplay_iq gives it
STEP_DB, LOWEST_DB = 3, -15


def pieces(path, peak=0.1):
    """The complex signal on the air, from the player's own packets. They hold the mirrored one."""
    source = rb_play.Source(str(path))
    source.scan(rb_play.Stop())
    source.set_level(peak)
    for b in source.payloads():
        v = np.frombuffer(b, ">i2").reshape(-1, 4)
        yield np.conj(v[:, 2] + 1j * v[:, 3]) / 32767
    source.f.close()


def sent(row):
    return np.concatenate(list(pieces(row["path"])))


def at_times(z, t):
    """The signal at the times t, in samples and between them. t from 1 to len(z) - 3."""
    n = -(-len(z) // 4800) * 4800 + 4800
    f = np.fft.fft(z, n)
    f = np.concatenate([f[:n // 2], np.zeros(n), f[n // 2:]]) * 2             # twice the rate, for the interpolation
    y = np.fft.ifft(f)
    t = 2 * t
    k = t.astype(int)
    d = t - k
    a, b, c, e = y[k - 1], y[k], y[k + 1], y[k + 2]
    return (-a * d * (d - 1) * (d - 2) / 6 + b * (d + 1) * (d - 1) * (d - 2) / 2 - c * (d + 1) * d * (d - 2) / 2
            + e * (d + 1) * d * (d - 1) / 6)


def channel(z, offset_hz=OFFSET_HZ, ppm=CLOCK_PPM):
    """Frequency offset, and a receiver whose clock is slow or fast by ppm."""
    n = np.arange(int(len(z) / (1 + ppm * 1e-6)) - 4)
    return at_times(z, n * (1 + ppm * 1e-6) + 1) * np.exp(2j * np.pi * offset_hz * n / FS)


def hour(a):
    """As channel(), piece by piece, with 5 s of noise before and after. The noise is set by the mean power of the first 20 s."""
    rate, pad, step = 1 + CLOCK_PPM * 1e-6, 4800, 10 * FS
    rng, noise, done, held, first = np.random.default_rng(7), None, 0, np.zeros(pad, complex), -pad
    source = pieces(a.source)
    with wave.open(str(a.out), "wb") as w:
        w.setparams((1, 2, FS, 0, "NONE", ""))

        def out(x):
            x = x + noise * rng.normal(size=len(x))
            w.writeframes(np.rint(np.clip(x * 5, -1, 1) * 32767).astype("<i2").tobytes())       # 0.1 is the peak
        ended = False
        while not ended:
            new = [held]
            while not ended and first + sum(map(len, new)) < (done + step) * rate + pad:
                z = next(source, None)
                ended = z is None
                new.append(np.zeros(pad, complex) if ended else z)
            held = np.concatenate(new)
            if noise is None:                    # real noise in 24 kHz, 3 kHz of it counted; the audio has half the power of z
                x = held[pad:pad + 20 * FS]
                noise = math.sqrt(float(np.vdot(x, x).real) / len(x) / 2 / 10 ** (a.snr_db / 10) * 8)
                out(np.zeros(5 * FS))
            count = int((first + len(held) - pad) / rate) - done if ended else step
            for n in np.array_split(np.arange(done, done + count), max(1, -(-count // step))):
                out((at_times(held, n * rate - first) * np.exp(2j * np.pi * OFFSET_HZ * n / FS)).real)
            done += count
            drop = int(done * rate) - pad - first
            held, first = held[drop:].copy(), first + drop
        out(np.zeros(5 * FS))
    return 0


def power(z, row):
    return float(np.vdot(z, z).real) / (row["length_s"] * FS)


def run(a, rows):
    """The level falls by 6 dB from the first burst to the last. The noise stays, set for --snr-db in the middle."""
    a.out.mkdir(parents=True)
    rng = np.random.default_rng(7)
    middle = 10 ** (-a.loss_db / 20)
    noise = math.sqrt(power(sent(rows[0]), rows[0]) * middle ** 2 / 10 ** (a.snr_db / 10) * FS / 3000 / 2)
    recorder = subprocess.Popen([sys.executable, str(HERE / "rx_record.py"), "--source", "stdin", "--rate", str(FS), "--format", "cs24_32",
                                 "--audio-offset-hz", str(DIAL), "--audio", "--audio-gain-db", "20", "--out-dir", str(a.out),
                                 "--name", "rx"], stdin=subprocess.PIPE)
    at = 0

    def emit(z):
        nonlocal at
        n = np.arange(at, at + len(z))
        z = z + noise * (rng.normal(size=len(z)) + 1j * rng.normal(size=len(z)))
        z = z * np.exp(2j * np.pi * (DIAL % FS * n % FS) / FS)               # the dial is at DIAL from the centre
        recorder.stdin.write(np.rint(np.stack([z.real, z.imag], 1) * (2 ** 23 - 1)).astype("<i4").tobytes())
        at += len(z)
    emit(np.zeros(5 * FS))
    with open(a.out / "sent.jsonl", "w") as f:
        for i, row in enumerate(rows):
            change = 3 - 6 * i / max(1, len(rows) - 1)
            z = channel(sent(row)) * middle * 10 ** (change / 20)
            wrong = 1.5 * (-1) ** i                      # the schedule may be 2 s off
            f.write(bench_run.schedule_line(row, at / FS + bench_run.FILE_AT_S + wrong))
            emit(z)
            emit(np.zeros(int(bench_run.pause(row, 10, 0.5) * FS)))
    recorder.stdin.close()
    return recorder.wait()


def sweep(a, rows):
    a.out.mkdir(parents=True)
    shard, shards = map(int, a.shard.split("/"))
    for row in rows[shard::shards]:
        x = channel(sent(row)).real
        x = np.concatenate([np.zeros(2 * FS), x, np.zeros(2 * FS)])
        p = float(x @ x) / (row["length_s"] * FS)
        rng = np.random.default_rng(row["seed"])
        for snr in range(LOWEST_DB, 3 * math.ceil(row["table_snr_db"] / 3) + 13, STEP_DB):
            y = x + math.sqrt(p / 10 ** (snr / 10) * 8) * rng.normal(size=len(x))         # 24 kHz of noise, 3 kHz counted
            y *= 0.8 / np.abs(y).max()
            name = f"{row['mode']}_{snr:+03d}"
            with wave.open(str(a.out / f"{name}.wav"), "wb") as w:
                w.setparams((1, 2, FS, 0, "NONE", ""))
                w.writeframes(np.rint(y * 32767).astype("<i2").tobytes())
            (a.out / f"{name}.json").write_text(json.dumps(dict(
                schema="recording-segment/1", receiver=row["receiver"], mode=row["tool_mode"], signal_s=row["length_s"],
                known=[dict(generator="conformance", seed=row["seed"], bytes=row["bytes"])])) + "\n")
    return 0


def seconds(text):
    return datetime.datetime.fromisoformat(text).timestamp()


class Recording:
    """A recorder's WAV files as one stretch of samples. Only what is asked for is read: this runs on the Pi that keys the
    radio, and an hour of samples does not fit into its memory."""

    def __init__(self, prefix):
        paths = sorted(prefix.parent.glob(prefix.name + "-[0-9]*.wav"))
        if not paths:
            sys.exit(f"no {prefix}-00000.wav")
        self.began, self.files, at = seconds(json.loads(Path(str(paths[0]) + ".json").read_text())["start_utc"]), [], 0
        for path in paths:
            with wave.open(str(path)) as w:
                self.files.append((path, at, at + w.getnframes()))
            at = self.files[-1][2]

    def read(self, a, b):
        """Samples a to b, from -1 to 1. What lies outside the recording is left out."""
        parts = [np.zeros(0, "<i2")]
        for path, first, end in self.files:
            lo, hi = max(a, first), min(b, end)
            if lo < hi:
                with wave.open(str(path)) as w:
                    w.setpos(lo - first)
                    parts.append(np.frombuffer(w.readframes(hi - lo), "<i2"))
        return np.concatenate(parts) / np.float32(32768)


def levels(prefix, schedule):
    """[(schedule line, dB of the burst's mean power against a full-scale 1, its signal-to-noise ratio)], between 300 and
    3300 Hz. The noise is taken from the two seconds that end 2.5 s before each burst's time in the schedule."""
    recording, out = Recording(prefix), []

    def level(a, b):
        y = recording.read(max(0, int(a * FS)), max(0, int(b * FS)))
        if len(y) < FS // 2:
            return None
        s = np.abs(np.fft.rfft(y)) ** 2
        return 2 * float(s[300 * len(y) // FS:3300 * len(y) // FS].sum()) / len(y) ** 2 + 1e-15
    for s in map(json.loads, schedule.read_text().splitlines()):
        at = s["start"] if type(s["start"]) in (int, float) else seconds(s["start"]) - recording.began
        noise, whole = level(at - 4.5, at - 2.5), level(at + 2, at + s["length_s"] - 2)
        if noise and whole:
            out.append((s, 10 * math.log10(whole), 10 * math.log10(max(whole - noise, 1e-15) / noise)))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("what", choices=["run", "sweep", "hour", "levels"])
    p.add_argument("source", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--snr-db", type=float, default=40)
    p.add_argument("--loss-db", type=float, default=30)
    p.add_argument("--shard", default="0/1")
    p.add_argument("--modes")
    a = p.parse_args()
    if a.what == "levels":
        for s, level, snr in levels(a.source, a.out):
            print(f"{s['receiver']:6} {s['mode'] or '-':7} {level:7.1f} dBFS   signal-to-noise {snr:5.1f} dB in 3 kHz")
        return 0
    if a.what == "hour":
        return hour(a)
    rows = bench_run.read_set(a.source.resolve(), only=a.modes.split(",") if a.modes else None)
    return (run if a.what == "run" else sweep)(a, rows)


if __name__ == "__main__":
    sys.exit(main())
