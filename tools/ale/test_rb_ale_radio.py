"""End-to-end test: a fake radio sends ALE on one channel only, and the real ale-scan must decode it there.

Needs ale-scan, ale-engine and make_ale_wav: set ALE_BIN to their directory and ALE_PLAN to the plan. Without them
only the audio tests run. Run: python3 tools/ale/test_rb_ale_radio.py
"""
import json
import os
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(HERE, "..")]
import rb_ale_radio  # noqa: E402
import rb_rx  # noqa: E402
import test_rb_rx  # noqa: E402

BIN, PLAN = os.environ.get("ALE_BIN"), os.environ.get("ALE_PLAN")
DIAL = 7102000


def tone(hz, n=48000, amp=2000):
    z = amp * np.exp(2j * np.pi * hz * np.arange(n) / 48000)
    return np.stack([z.real, -z.imag], axis=1).round().astype("<i4")    # mirrored, as the radio sends it


class Audio(unittest.TestCase):
    def level(self, hz):
        d = rb_ale_radio.UpperSideband(45)
        x = np.frombuffer(b"".join(d(b) for b in np.split(tone(hz), 96)), "<i2").astype(float)[4800:]
        return 10 * np.log10((x**2).mean() + 1e-9)

    def test_upper_sideband_passes_and_lower_is_rejected(self):
        ref = self.level(1500)
        for hz in (750, 1000, 2500):                                   # ALE's tones run from 750 to 2500 Hz
            self.assertLess(abs(self.level(hz) - ref), 0.5, hz)
        for hz in (-750, -1500, -2500, 5000):
            self.assertLess(self.level(hz) - ref, -45, hz)

    def test_blocks_join_without_a_seam(self):
        whole, parts = rb_ale_radio.UpperSideband(45), rb_ale_radio.UpperSideband(45)
        x = tone(1234, 4800)
        self.assertEqual(whole(x), b"".join(parts(b) for b in np.split(x, 10)))


class AleRadio(test_rb_rx.FakeRadio):
    """Plays signal (analytic, 48 kHz) only while tuned to DIAL; noise elsewhere."""

    def __init__(self, signal):
        super().__init__()
        self.signal = signal
        rng = np.random.default_rng(1)
        self.noise = 30 * (rng.normal(size=48000) + 1j * rng.normal(size=48000))
        self.seen = 0
        self.dial = 0

    def packet(self, seq):
        for p in self.received[self.seen:]:
            for f in (11, 523):
                if p[:4] == b"\xef\xfe\x01\x02" and p[f] == rb_rx.RX1_FREQ:
                    self.dial = struct.unpack(">I", p[f + 1:f + 5])[0]
        self.seen = len(self.received)
        k = np.arange(seq * 126, (seq + 1) * 126)
        z = self.noise[k % 48000] + (self.signal[k % len(self.signal)] if self.dial == DIAL else 0)
        body = np.zeros((126, 8), np.uint8)
        for col, v in ((0, z.real.astype(int)), (3, -z.imag.astype(int))):
            for b in range(3):
                body[:, col + b] = (v >> (16 - 8 * b)) & 0xFF
        head = b"\x7f\x7f\x7f" + bytes(5)
        return b"\xef\xfe\x01\x06" + struct.pack(">I", seq) + head + body[:63].tobytes() + head + body[63:].tobytes()


@unittest.skipUnless(BIN and PLAN, "ALE_BIN and ALE_PLAN not set")
class EndToEnd(unittest.TestCase):
    def test_ale_scan_decodes_the_right_channel(self):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run([BIN + "/make_ale_wav", "--sound", "KY4TST", d + "/a.wav", "20", "8", "1"], check=True,
                           capture_output=True)
            with wave.open(d + "/a.wav") as w:
                x = np.frombuffer(w.readframes(w.getnframes()), "<i2").astype(float)
            X = np.fft.fft(x)
            X[len(x) // 2:] = 0
            up = np.zeros(len(x) * 6, complex)
            up[:len(x) // 2] = X[:len(x) // 2]
            radio = AleRadio(np.fft.ifft(up) * 6 * 2 * 0.1)
            radio.start()
            with open(HERE + "/radioberry.json") as f:
                conf = json.load(f)
            with open(d + "/conf.json", "w") as f:
                json.dump(dict(conf, port=radio.port), f)
            env = dict(os.environ, PATH=HERE + ":" + os.environ["PATH"])
            p = subprocess.run([BIN + "/ale-scan", "--source", "cat-audio", "--plan", PLAN, "--data-file", d + "/conf.json",
                                "--cat-port", d + "/audio", "--audio-device", d + "/audio", "--cat-helper",
                                HERE + "/rb_ale_radio.py", "--no-wwv", "--stop-at", str(time.time() + 30), "-v"],
                               capture_output=True, text=True, timeout=80, env=env)
            radio.quit = True
            radio.join()
            words = [json.loads(s) for s in p.stdout.splitlines() if s.startswith("{")]
            print(p.stderr[-1500:], p.stdout[:700], len(words), "words")
            self.assertEqual(p.returncode, 0)
            self.assertGreater(len(words), 5)
            self.assertIn("KY4", p.stdout)
            self.assertIn(str(DIAL)[:4], p.stdout)
            for q in radio.received:
                self.assertEqual((q[11] | q[523]) & 1, 0)
                if q[:4] == b"\xef\xfe\x01\x02":
                    self.assertFalse(any(q[16:520]) or any(q[528:1032]))
            self.assertEqual(radio.received[-1][:4], b"\xef\xfe\x04\x00")


if __name__ == "__main__":
    unittest.main()
