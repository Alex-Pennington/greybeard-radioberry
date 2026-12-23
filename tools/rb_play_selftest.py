#!/usr/bin/env python3
"""Measure what rb_play.py needs on this computer, against a simulated radio. Prints one JSON line.

It opens no real radio: the player is pointed at a free loopback port, where a simulated radio listens,
and its cutoff command is "true". Takes about a minute. Stop other work on the computer first.
"""
import argparse
import json
import os
import platform
import signal
import struct
import subprocess
import sys
import tempfile
import time
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_play  # noqa: E402
from test_rb_rx import FakeRadio  # noqa: E402

PLAYER = os.path.join(HERE, "rb_play.py")


class Fpga:
    """The transmit buffer as docs/RB_PLAY_NOTES.md (branch pool/radioberry-player-1223-9c23) describes it.
    Times are in samples of the radio's own clock."""

    def __init__(self, key_delay=0):
        self.key_delay = key_delay
        self.unkey()
        self.underruns = self.overruns = 0
        self.lowest, self.highest = rb_play.FPGA_BUFFER, 0

    def unkey(self):
        self.keyed_at, self.level, self.dry, self.dropping = None, 0.0, False, False

    def read_to(self, t):
        if t > self.at:
            self.level -= t - self.at
            self.at = t
        if self.level < 0:
            self.underruns += not self.dry
            self.dry, self.level = True, 0.0

    def write(self, t, n):
        if self.keyed_at is None:
            self.keyed_at = t + self.key_delay
            self.at = self.keyed_at + rb_play.PRETX       # when the transmitter starts to read
        if t < self.keyed_at:
            return
        self.read_to(t)
        self.lowest = min(self.lowest, self.level) if t > self.keyed_at + 9600 else self.lowest
        self.dropping = self.dropping and self.level > 1024
        if self.level + n > rb_play.FPGA_BUFFER:
            self.overruns += not self.dropping
            self.dropping = True
        if not self.dropping:
            self.level += n
            self.dry = False
        self.highest = max(self.highest, self.level)


class LoadRadio(FakeRadio):
    """The fake radio of the receive tests, with the transmit buffer added."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.fpga = Fpga()
        self.keyed = False
        radio = self

        class Tap(list):
            def append(self, p):
                super().append(p)
                radio.look(p)
        self.received = Tap()
        self.body = FakeRadio.packet(self, 0)[8:]

    def packet(self, seq):              # the same samples each time: cheap on a small computer
        return b"\xef\xfe\x01\x06" + struct.pack(">I", seq) + self.body

    def look(self, p):
        if p[:4] != b"\xef\xfe\x01\x02":
            return
        if (p[11] | p[523]) & 1:
            self.keyed = True
            self.fpga.write(time.monotonic() * self.rate, 126)
        elif self.keyed:
            self.keyed = False
            self.fpga.unkey()


def write_wav(path, seconds):
    t = np.arange(int(seconds * 48000)) / 48000
    x = 0.2 * (np.sin(2 * np.pi * 700 * t) + np.sin(2 * np.pi * 2900 * t))
    with wave.open(path, "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", ""))
        w.writeframes(np.rint(x * 32767).astype("<i2").tobytes())


def write_iq(path, z, kind="ci16_le"):
    v = np.stack([z.real, z.imag], 1)
    (np.rint(v * 32767).astype("<i2") if kind == "ci16_le" else v.astype("<f4")).tofile(path)
    with open(path + ".json", "w") as f:
        json.dump({"rate": 48000, "format": kind, "mirrored": False}, f)


def command(radio, folder, *extra):
    return [sys.executable, PLAYER, "--port", str(radio.port), "--dummy-load-confirmed", "--tx-freq", "10000000",
            "--log-dir", folder, "--state", os.path.join(folder, "rest"), "--cut-command", "true",
            "--duty", "0.9", *extra]


def start_radio():
    r = LoadRadio()
    r.start()
    return r


def play(path, folder):
    r = start_radio()
    p = subprocess.run(command(r, folder, path), capture_output=True, text=True)
    r.quit = True
    r.join()
    if p.returncode not in (0, 6):
        raise SystemExit(f"self-test failed: {p.stderr}")
    log = json.loads(p.stdout)
    return {"cpu_seconds_per_second": log["cpu_seconds_per_second"], "peak_memory_mb": log["peak_memory_mb"],
            "disk_bytes_per_second": round(log["file_bytes_read"] / log["file_seconds"]),
            "check_seconds_per_second": round(log["scan_seconds"] / log["file_seconds"], 4),
            "underruns": log["underruns"], "underruns_in_radio": r.fpga.underruns,
            "overruns_in_radio": r.fpga.overruns, "late_packets": log["late_packets"],
            "lowest_buffer_ms": log["lowest_buffer_ms"]}


def pauses(path, folder):
    """Stop the player for longer and longer; the last pause without an underrun, and the first with one."""
    r = start_radio()
    p = subprocess.Popen(command(r, folder, path), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    while not r.keyed and p.poll() is None:
        time.sleep(0.01)
    time.sleep(1)
    survived, failed = None, None
    for ms in range(10, 121, 5):
        before = r.fpga.underruns
        p.send_signal(signal.SIGSTOP)
        time.sleep(ms / 1000)
        p.send_signal(signal.SIGCONT)
        time.sleep(0.25)
        if r.fpga.underruns > before:
            failed = ms
            break
        survived = ms
    p.send_signal(signal.SIGTERM)
    p.wait()
    r.quit = True
    r.join()
    return {"longest_pause_survived_ms": survived, "first_pause_with_underrun_ms": failed}


def model():
    try:
        with open("/proc/device-tree/model") as f:
            return f.read().strip("\0\n")
    except OSError:
        return None


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--seconds", type=float, default=15, help="length of each of the two test files")
    a = a.parse_args()
    with tempfile.TemporaryDirectory() as d:
        wav, iq = os.path.join(d, "a.wav"), os.path.join(d, "b.iq")
        write_wav(wav, a.seconds)
        n = np.arange(int(a.seconds * 48000))
        write_iq(iq, 0.5 * np.exp(2j * np.pi * 1500 / 48000 * n))
        out = {"radio": "simulated", "model": model(), "machine": platform.machine(), "cores": os.cpu_count(),
               "kernel": platform.release(), "python": platform.python_version(), "numpy": np.__version__,
               "audio": play(wav, d), "iq": play(iq, d), "pause": pauses(iq, d)}
    print(json.dumps(out))


if __name__ == "__main__":
    main()
