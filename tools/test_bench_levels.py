#!/usr/bin/env python3
"""Tests for `bench_sim.py levels`: the figures of a recording in several files, and the memory it takes. It runs on the Pi
that keys the radio, where a program that takes too much memory can cost the player or its cutoff."""
import datetime
import json
import math
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_sim  # noqa: E402

FS = 48000
BEGAN = "2030-01-01T00:00:00+00:00"


def reference(x, schedule):
    """What `levels` must give, from the whole recording in memory."""
    out, began = [], datetime.datetime.fromisoformat(BEGAN).timestamp()

    def level(a, b):
        y = x[max(0, int(a * FS)):max(0, int(b * FS))]
        if len(y) < FS // 2:
            return None
        s = np.abs(np.fft.rfft(y)) ** 2
        return 2 * float(s[300 * len(y) // FS:3300 * len(y) // FS].sum()) / len(y) ** 2 + 1e-15
    for s in schedule:
        at = s["start"] if type(s["start"]) in (int, float) else datetime.datetime.fromisoformat(s["start"]).timestamp() - began
        noise, whole = level(at - 4.5, at - 2.5), level(at + 2, at + s["length_s"] - 2)
        if noise and whole:
            out.append((s, 10 * math.log10(whole), 10 * math.log10(max(whole - noise, 1e-15) / noise)))
    return out


def burst(start, length_s):
    return dict(start=start, length_s=length_s, receiver="serial", mode="600S", seed=1, bytes=9)


class Levels(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)

    def write_schedule(self, schedule):
        (self.d / "sent.jsonl").write_text("".join(json.dumps(s) + "\n" for s in schedule))
        return self.d / "sent.jsonl"

    def test_the_figures_across_the_borders_of_files(self):
        x = np.random.default_rng(1).normal(scale=30, size=60 * FS)
        for at in (3, 14, 30, 50):
            n = np.arange(8 * FS)
            x[at * FS:(at + 8) * FS] += (1000 + 50 * at) * np.sin(2 * np.pi * 1800 / FS * n)
        x = np.rint(x).astype("<i2")
        # Borders in a burst, in the noise before one, and a file shorter than a window.
        for i, (a, b) in enumerate([(0, 10 * FS + 1), (10 * FS + 1, 17 * FS), (17 * FS, 17 * FS + 7777), (17 * FS + 7777, 47 * FS), (47 * FS, 60 * FS)]):
            with wave.open(str(self.d / f"rx-1-{i:05d}.wav"), "wb") as w:
                w.setparams((1, 2, FS, 0, "NONE", ""))
                w.writeframes(x[a:b].tobytes())
        (self.d / "rx-1-00000.wav.json").write_text(json.dumps(dict(start_utc=BEGAN)))
        # The first lacks part of its noise, the last but one runs past the end, the last lies outside.
        schedule = [burst(3.0, 8.0), burst(14.123, 8.0), burst("2030-01-01T00:00:30.250000+00:00", 7.5), burst(50, 14.0), burst(90, 8.0)]
        got = bench_sim.levels(self.d / "rx-1", self.write_schedule(schedule))
        self.assertEqual(got, reference(x / np.float32(32768), schedule))
        self.assertEqual(len(got), 4)

    def peak_mb(self, folder, length_s):
        """Peak memory of a process of its own that reads a silent recording in files of 600 s, with a burst at each end."""
        folder.mkdir()
        for i, at in enumerate(range(0, length_s, 600)):
            path, frames = folder / f"rx-1-{i:05d}.wav", min(600, length_s - at) * FS
            with wave.open(str(path), "wb") as w:
                w.setparams((1, 2, FS, frames, "NONE", ""))
                w.writeframesraw(b"")
                w._datawritten = 2 * frames                 # so that the header keeps its length; the file stays sparse
            with open(path, "r+b") as f:
                f.truncate(44 + 2 * frames)
        (folder / "rx-1-00000.wav.json").write_text(json.dumps(dict(start_utc=BEGAN)))
        schedule = self.write_schedule([burst(5, 34.0), burst(length_s - 40, 34.0)])
        code = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); import bench_sim, rb_play; "
                "print(len(bench_sim.levels(Path(sys.argv[2]), Path(sys.argv[3]))), rb_play.peak_memory_mb())")
        r = subprocess.run([sys.executable, "-c", code, str(HERE), str(folder / "rx-1"), str(schedule)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        bursts, peak = r.stdout.split()
        self.assertEqual(bursts, "2")
        return float(peak)

    def test_the_memory_does_not_grow_with_the_recording(self):
        short, long = self.peak_mb(self.d / "short", 100), self.peak_mb(self.d / "long", 3600)
        print(f"peak memory of levels: {short} MB for 100 s, {long} MB for 3600 s", file=sys.stderr)
        self.assertLess(long, short + 10)


if __name__ == "__main__":
    unittest.main()
