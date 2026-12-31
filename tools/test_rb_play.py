"""Tests for rb_play.py against a simulated radio. Run: python3 -m unittest discover -s tools

The two one-hour tests take most of the time. To run the classes side by side:
for c in Hour Play Paths Cut Refuse Parts; do python3 tools/test_rb_play.py $c & done; wait
"""
import ctypes
import glob
import json
import os
import random
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
import wave

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_play  # noqa: E402
import rb_rx  # noqa: E402
import rb_play_selftest as st  # noqa: E402
from rb_play import FILL, LEAD, PACKET, TAIL  # noqa: E402
from test_rb_tx_load import end_cutoffs_later, keyed  # noqa: E402

PREFIX = "import sys; sys.path.insert(0, %r); import rb_play, time\n" % HERE


def data(p):
    return p[:4] == b"\xef\xfe\x01\x02"


def words(p):
    """The I and Q words of one packet."""
    return np.frombuffer(p[16:520] + p[528:1032], ">i2").reshape(-1, 4)[:, 2:].astype(int)


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        end_cutoffs_later(self, d.name)
        self.dir, self.cut = d.name, os.path.join(d.name, "cut")
        self.radio = self.new_radio()

    def new_radio(self, **kw):
        r = st.LoadRadio(**kw)
        r.start()
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        return r

    def iq(self, seconds=0.5, amp=0.5, name="x.iq", kind="ci16_le"):
        path = os.path.join(self.dir, name)
        st.write_iq(path, amp * np.exp(2j * np.pi / 48 * np.arange(int(seconds * 48000))), kind)
        return path

    def command(self, *extra, patch=None):
        c = st.command(self.radio, self.dir, "--cut-command", f"touch {self.cut}", *extra)
        return [sys.executable, "-c", PREFIX + patch + "\nsys.exit(rb_play.main())", *c[2:]] if patch else c

    def run_tool(self, *extra, expect=0, patch=None):
        p = subprocess.run(self.command(*extra, patch=patch), capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, expect, p.stderr + p.stdout)
        time.sleep(0.05)
        return p

    def start(self, *extra, patch=None):
        """Run until the file is playing."""
        p = subprocess.Popen(self.command(*extra, patch=patch), stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 15
        while sum(map(keyed, list(self.radio.received))) < LEAD + FILL + 50:
            self.assertLess(time.time(), end, "never keyed")
            time.sleep(0.02)
        return p

    def log(self):
        logs = sorted(glob.glob(os.path.join(self.dir, "rb_play_*.json")))
        with open(logs[-1]) as f:
            return json.load(f)

    def assert_unkeyed(self):
        got = list(self.radio.received)
        self.assertEqual(got[-1][:4], b"\xef\xfe\x04\x00")
        last = max(i for i, p in enumerate(got) if keyed(p))
        after = [p for p in got[last + 1:] if data(p)]
        self.assertGreater(len(after) * PACKET / 48000, 0.35)      # the host repeats its key state every 0.1 s
        self.assertFalse(any(any(p[16:520]) or any(p[528:]) for p in after))

    def assert_never_keyed(self):
        self.assertFalse(any(map(keyed, self.radio.received)))


class Play(Base):
    def test_exact_samples_conjugated_once(self):
        path = os.path.join(self.dir, "r.iq")
        rng = np.random.default_rng(1)
        v = rng.integers(-23000, 23000, (20011, 2))
        v.astype("<i2").tofile(path)
        with open(path + ".json", "w") as f:
            json.dump({"rate": 48000, "format": "ci16_le", "mirrored": False}, f)
        self.run_tool(path, "--drive", "32")
        got = np.concatenate([words(p) for p in self.radio.received if keyed(p)])
        start = (LEAD + FILL) * PACKET
        self.assertFalse(got[:start].any())
        np.testing.assert_array_equal(got[start:start + len(v)], v * [1, -1])
        self.assertFalse(got[start + len(v):].any())
        self.assertGreaterEqual(len(got) - start - len(v), TAIL * PACKET)
        self.assert_unkeyed()
        self.assertFalse(os.path.exists(self.cut))
        regs = {f[0] & 0xFE: f[1:5] for p in self.radio.received if keyed(p) for f in (p[11:16], p[523:528])}
        self.assertEqual(regs[0x12], bytes([32, 0, 0, 0]))          # drive set; PA, tuner and filter bits off
        log = self.log()
        self.assertEqual((log["samples_sent"], log["drive"], log["underruns"], log["cutoff"], log["result"]),
                         (20011, 32, 0, "not needed", "ok"))
        with open(path, "rb") as f:
            self.assertEqual(log["sha256"], __import__("hashlib").sha256(f.read()).hexdigest())
        self.assertLess(log["key_utc"], log["stop_utc"])
        self.assertLessEqual(log["stop_utc"], log["unkey_utc"])
        self.assertNotIn("10000000", json.dumps(log))               # no frequency in the log
        self.assertEqual((self.radio.fpga.underruns, self.radio.fpga.overruns), (0, 0))

    def test_audio_comes_out_as_upper_sideband(self):
        path = os.path.join(self.dir, "a.wav")
        x = 0.5 * np.sin(2 * np.pi * 1000 / 48000 * np.arange(48000))
        with wave.open(path, "wb") as w:
            w.setparams((1, 2, 48000, 0, "NONE", ""))
            w.writeframes(np.rint(x * 32767).astype("<i2").tobytes())
        self.run_tool(path)
        v = np.concatenate([words(p) for p in self.radio.received if keyed(p)])[15000:15000 + 24000]
        sent = v[:, 0] + 1j * v[:, 1]
        air = np.conj(sent)                                         # the real radio mirrors what it is sent
        s = np.abs(np.fft.fft(air * np.hanning(len(air)))) / len(air) * 2 / 32767
        up, down = s[500], s[-500]
        self.assertAlmostEqual(up, 0.5, delta=0.005)
        self.assertLess(20 * np.log10(down / up), -60)

    def test_unkeyed_session_runs_before_every_key_up(self):
        self.run_tool(self.iq(0.3), self.iq(0.3, name="y.iq"), "--duty", "0.5")
        kinds = "".join("K" if keyed(p) else "s" if p == rb_rx.START else "e" if p == rb_rx.STOP else
                        "." if data(p) else "" for p in self.radio.received)
        runs = "".join(k for i, k in enumerate(kinds) if i == 0 or kinds[i - 1] != k)
        self.assertEqual(runs, ".s.e.s.K.e.s.e.s.K.e")

    def test_rest_between_files_and_between_runs(self):
        times = []
        real, self.radio.look = self.radio.look, lambda p: (times.append(time.monotonic()) if keyed(p) else None, real(p))
        a, b = self.iq(0.7), self.iq(0.7, name="y.iq")
        self.run_tool(a, b, "--duty", "0.25")
        self.run_tool(a, "--duty", "0.25")
        gaps = [y - x for x, y in zip(times, times[1:]) if y - x > 0.5]
        self.assertEqual(len(gaps), 2)
        self.assertGreater(min(gaps), 0.95 * 3)

    def test_peak_scales_the_file(self):
        self.run_tool(self.iq(0.2, amp=0.8, kind="cf32_le"), "--peak", "0.25")
        v = np.concatenate([words(p) for p in self.radio.received if keyed(p)])
        self.assertAlmostEqual(np.hypot(*v.T).max() / 32767, 0.25, delta=0.001)
        self.assertAlmostEqual(self.log()["file_peak"], 0.8, delta=0.001)
        self.assertAlmostEqual(self.log()["file_rms"], 0.8, delta=0.001)

    def test_a_two_second_disk_stall_causes_no_underrun(self):
        self.run_tool(self.iq(7), patch="""
real = rb_play.Source.payloads
def slow(self):
    for i, b in enumerate(real(self)):
        if i == 7: time.sleep(2)
        yield b
rb_play.Source.payloads = slow""")
        self.assertEqual((self.log()["underruns"], self.radio.fpga.underruns), (0, 0))


class Tones(Base):
    """rb_play_tones.py: the files for the first steps."""

    def test_the_two_files(self):
        folder = os.path.join(self.dir, "new")
        p = subprocess.run([os.path.join(HERE, "rb_play_tones.py"), folder], capture_output=True, text=True, check=True)
        files = p.stdout.split()
        self.assertEqual(files, [os.path.join(folder, f"tone_{n}s.wav") for n in (5, 50)])
        for path, seconds in zip(files, (5, 50)):
            with self.subTest(seconds):
                source = rb_play.Source(path)
                self.addCleanup(source.f.close)
                source.scan(rb_play.Stop())
                self.assertEqual(source.frames, seconds * 48000)
                self.assertAlmostEqual(source.peak, 0.5, delta=0.002)       # so --peak sets the level of the steady tone

    def test_the_short_one_is_sent_as_one_carrier_1000_hz_up(self):
        subprocess.run([os.path.join(HERE, "rb_play_tones.py"), self.dir], check=True, stdout=subprocess.DEVNULL)
        self.run_tool(os.path.join(self.dir, "tone_5s.wav"), "--peak", "0.1")
        v = np.concatenate([words(p) for p in self.radio.received if keyed(p)])[48000:4 * 48000]
        air = np.conj(v[:, 0] + 1j * v[:, 1]) / 32767                       # the real radio mirrors what it is sent
        s = np.abs(np.fft.fft(air * np.hanning(len(air)))) / len(air) * 2
        self.assertAlmostEqual(s[3000], 0.1, delta=0.001)
        s[2997:3004] = 0
        self.assertLess(20 * np.log10(s.max() / 0.1), -60)


    def test_another_tone_and_length_in_one_file(self):
        p = subprocess.run([os.path.join(HERE, "rb_play_tones.py"), self.dir, "--hz", "1233", "--seconds", "12"],
                           capture_output=True, text=True, check=True)
        path = os.path.join(self.dir, "tone_12s_1233hz.wav")
        self.assertEqual((p.stdout.split(), sorted(glob.glob(os.path.join(self.dir, "*.wav")))), ([path], [path]))
        with wave.open(path) as w:
            x = np.frombuffer(w.readframes(w.getnframes()), "<i2") / 32767
        self.assertEqual(len(x), 12 * 48000)
        # Over the block of 10 s at which the file is written: the same tone all the way.
        t = np.arange(960, len(x) - 960)
        np.testing.assert_allclose(x[t], 0.5 * np.sin(2 * np.pi * 1233 / 48000 * t), atol=2 / 32767)

    def test_without_options_the_bytes_are_those_of_before(self):
        subprocess.run([os.path.join(HERE, "rb_play_tones.py"), self.dir], check=True, stdout=subprocess.DEVNULL)
        for seconds in (5, 50):                             # the way they were made before, all at once
            x = 0.5 * np.sin(2 * np.pi * 1000 / 48000 * np.arange(seconds * 48000))
            ramp = np.sin(np.pi / 2 * np.arange(960) / 960) ** 2
            x[:960] *= ramp
            x[-960:] *= ramp[::-1]
            old = os.path.join(self.dir, "old.wav")
            with wave.open(old, "wb") as w:
                w.setparams((1, 2, 48000, 0, "NONE", ""))
                w.writeframes(np.rint(x * 32767).astype("<i2").tobytes())
            with open(old, "rb") as a, open(os.path.join(self.dir, f"tone_{seconds}s.wav"), "rb") as b:
                self.assertEqual(a.read(), b.read())


class RxGain(Base):
    """--rx-gain changes the receive gain register while keyed, and nothing else."""

    def registers(self, *extra):
        self.radio = self.new_radio()
        self.run_tool(self.iq(0.2), "--drive", "32", "--state", os.path.join(self.dir, f"rest{len(extra)}"), *extra)
        sets = [{f[0] & 0xFE: f[1:5] for p in self.radio.received if keyed(p) == k and data(p)
                 for f in (p[11:16], p[523:528])} for k in (True, False)]
        return sets[0], sets[1], self.log()

    def test_default_is_as_before_and_another_gain_changes_one_register(self):
        keyed0, idle0, log0 = self.registers()
        self.assertEqual(keyed0, {0x00: bytes([0, 0, 0, 4]), 0x04: (10_000_000).to_bytes(4, "big"),
                                  0x14: bytes([0, 0, 0, 0x40]), 0x12: bytes([32, 0, 0, 0]),
                                  0x02: (10_000_000).to_bytes(4, "big")})
        keyed20, idle20, log20 = self.registers("--rx-gain", "20")
        self.assertEqual(keyed20, {**keyed0, 0x14: bytes([0, 0, 0, 0x40 | 32])})       # PA and drive as before
        self.assertEqual(idle0[0x12], bytes(4))
        self.assertEqual(idle20[0x12], bytes(4))
        self.assertEqual((log0["rx_gain"], log20["rx_gain"]), (-12, 20))

    def test_out_of_range_is_refused(self):
        for bad in ("-13", "49", "1.5"):
            with self.subTest(bad):
                self.run_tool(self.iq(0.2), "--rx-gain", bad, expect=2)
        self.assert_never_keyed()


class Paths(Base):
    """Every way out of a transmission unkeys the radio."""

    def test_signals(self):
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(sig):
                self.radio = self.new_radio()
                p = self.start(self.iq(10))
                p.send_signal(sig)
                p.send_signal(sig)              # a second one must not break into the unkeying
                self.assertEqual(p.wait(10), 1)
                time.sleep(0.05)
                self.assert_unkeyed()
                self.assertFalse(os.path.exists(self.cut))
                self.assertIn(sig.name, self.log()["result"])

    def test_file_error_while_keyed(self):
        path = self.iq(10)
        p = self.start(path)
        os.truncate(path, 400000)
        self.assertEqual(p.wait(15), 2)
        time.sleep(0.05)
        self.assert_unkeyed()
        self.assertFalse(os.path.exists(self.cut))
        self.assertIn("shorter", self.log()["result"])

    def test_program_fault_while_keyed(self):
        self.run_tool(self.iq(3), expect=2, patch="""
real = rb_play.Player.level
rb_play.Player.level = lambda s, *a: real(s, *a) if s.file_packets < 100 else 1 / 0""")
        self.assert_unkeyed()
        self.assertIn("ZeroDivisionError", self.log()["result"])

    def test_own_limit_unkeys_before_the_cutoff(self):
        self.run_tool(self.iq(0.5), expect=2, patch=ENDLESS)
        self.assert_unkeyed()
        self.assertFalse(os.path.exists(self.cut))
        self.assertIn("past the planned end", self.log()["result"])

    def test_silent_radio_cannot_confirm_the_unkeying_so_the_cutoff_fires(self):
        p = self.start(self.iq(10))
        self.radio.silent = True
        self.assertEqual(p.wait(15), 5)
        self.assertTrue(os.path.exists(self.cut))
        self.assertEqual(self.log()["cutoff"], "fired")

    def test_underrun_is_detected(self):
        p = self.start(self.iq(2))
        p.send_signal(signal.SIGSTOP)
        time.sleep(0.15)
        p.send_signal(signal.SIGCONT)
        self.assertEqual(p.wait(15), 6)
        time.sleep(0.05)
        self.assert_unkeyed()
        self.assertGreaterEqual(self.radio.fpga.underruns, 1)
        log = self.log()
        self.assertGreaterEqual(log["underruns"], 1)
        self.assertGreater(log["late_packets"], 0)
        self.assertAlmostEqual(log["underrun_samples"] / 48000, 0.15 - 0.055, delta=0.04)


ENDLESS = """
import itertools
real = rb_play.Player.payloads
rb_play.Player.payloads = lambda s, r: itertools.chain(real(s, r), itertools.repeat(bytes(1008)))"""


class Cut(Base):
    def wait_for_cut(self, seconds):
        end = time.time() + seconds
        while not os.path.exists(self.cut) and time.time() < end:
            time.sleep(0.02)
        self.assertTrue(os.path.exists(self.cut))

    def test_killed_player(self):
        p = self.start(self.iq(10))
        p.kill()
        self.wait_for_cut(1.5)
        self.assertIn("no end was recorded", self.log()["result"])

    def test_stalled_player(self):
        p = self.start(self.iq(10))
        p.send_signal(signal.SIGSTOP)
        self.wait_for_cut(1.5)
        p.send_signal(signal.SIGCONT)
        self.assertEqual(p.wait(15), 5)
        self.assertEqual(self.log()["cutoff"], "fired")

    def test_overlong_keying(self):
        # The player's own limit is taken away, so only the cutoff's limit is left.
        p = self.start(self.iq(0.5), patch=ENDLESS + """
import math
keyed = rb_play.Player.keyed
rb_play.Player.keyed = lambda s, r, c, limit: keyed(s, r, c, math.inf)""")
        self.assertFalse(os.path.exists(self.cut))
        self.wait_for_cut(5)
        self.assertEqual(p.wait(15), 5)

    def test_player_unkeys_when_the_cutoff_dies(self):
        p = self.start(self.iq(10))
        with open(f"/proc/{p.pid}/task/{p.pid}/children") as f:
            os.kill(int(f.read().split()[0]), signal.SIGKILL)
        self.assertEqual(p.wait(15), 5)
        time.sleep(0.05)
        self.assert_unkeyed()


class Refuse(Base):
    def refused(self, *extra, says=""):
        p = self.run_tool(*extra, expect=2)
        self.assertIn(says, p.stderr)
        self.assert_never_keyed()

    def test_limits(self):
        x = self.iq(0.2)
        self.refused(self.iq(61, name="l.iq"), "--max-key-seconds", "60", says="max-key-seconds")
        for bad in (["--max-key-seconds", "3701"], ["--duty", "1"], ["--drive", "256"], ["--peak", "1.1"],
                    ["--tx-freq", "1000000"], ["--cut-command", "/no/such/command"]):
            with self.subTest(bad):
                self.refused(x, *bad)
        c = [w for w in self.command(x) if w != "--dummy-load-confirmed"]
        self.assertEqual(subprocess.run(c, capture_output=True).returncode, 2)
        self.assert_never_keyed()

    def test_files(self):
        self.refused(self.iq(0.2, amp=1.2, kind="cf32_le"), says="would clip")
        self.refused(self.iq(0.2, amp=0), says="silent")
        self.refused(self.iq(0.2, amp=float("nan"), kind="cf32_le"), says="not numbers")
        path = self.iq(0.2)
        for side in ({"rate": 44100, "format": "ci16_le", "mirrored": False}, {"rate": 48000, "format": "ci16_le"},
                     {"rate": 48000, "format": "int32", "mirrored": False}):
            with open(path + ".json", "w") as f:
                json.dump(side, f)
            self.refused(path, says="sidecar")
        os.unlink(path + ".json")
        self.refused(path)
        wav = os.path.join(self.dir, "a.wav")
        for channels, rate, hz, says in ((2, 48000, 1000, "mono"), (1, 8000, 1000, "48000"), (1, 48000, 9000, "passband")):
            with wave.open(wav, "wb") as w:
                w.setparams((channels, 2, rate, 0, "NONE", ""))
                x = 9000 * np.sin(2 * np.pi * hz / 48000 * np.arange(24000))
                w.writeframes(x.astype("<i2").tobytes())
            self.refused(wav, says=says)
        os.truncate(wav, 20000)
        self.refused(wav)

    def test_no_key_up_when_the_unkeyed_session_fails(self):
        self.radio = self.new_radio(silent=True)
        self.refused(self.iq(0.2), says="no samples")

    def test_no_key_up_when_the_key_input_is_active(self):
        self.radio = self.new_radio(key=1)
        self.run_tool(self.iq(0.2), expect=3)
        self.assert_never_keyed()

    def test_check_uses_no_radio(self):
        p = subprocess.run([sys.executable, st.PLAYER, "--check", self.iq(1)], capture_output=True, text=True)
        self.assertAlmostEqual(json.loads(p.stdout)["file_peak"], 0.5, delta=0.001)
        self.assertEqual(self.radio.received, [])


class Parts(unittest.TestCase):
    def test_passband(self):
        t = np.arange(rb_play.BLOCK) / 48000
        for hz, low, high in ((300, -0.1, 0.1), (1800, -0.1, 0.1), (3300, -0.1, 0.1), (200, -6.5, -5.5),
                              (3400, -6.5, -5.5), (100, -120, -50), (3500, -120, -50)):
            z = next(rb_play.analytic([np.cos(2 * np.pi * hz * t)]))[2000:-2000]
            with self.subTest(hz):
                db = 20 * np.log10(np.abs(np.vdot(np.exp(2j * np.pi * hz * t[:len(z)]), z)) / len(z))
                self.assertTrue(low < db < high, db)

    def test_blocks_join_without_a_seam(self):
        x = np.random.default_rng(2).normal(size=3 * rb_play.BLOCK) * 0.1
        parts = np.concatenate(list(rb_play.analytic(np.split(x, 3))))
        n = np.arange(rb_play.TAPS) - 511
        h = np.sinc(3200 / 48000 * n) * np.hamming(rb_play.TAPS)
        h = 2 * h / h.sum() * np.exp(1j * np.pi * 3600 / 48000 * n)
        np.testing.assert_allclose(parts, np.convolve(x, h), atol=1e-9)

    def test_padding_only_after_the_last_sample(self):
        """The file packets hold the filtered signal without a break, whatever the length: only the last packet
        is filled up, and their number is the one that planned_seconds counts."""
        block, rng, silence = rb_play.BLOCK, np.random.default_rng(3), bytes(PACKET * 8)
        lengths = (1, 111, 112, 125, PACKET, PACKET + 1, 1000, 100 * PACKET,                  # less than one block
                   block - 1, block, block + 1, block + PACKET, 2 * block, 2 * block + 113)
        with tempfile.TemporaryDirectory() as d:
            for kind in ("wav", "ci16_le", "cf32_le"):
                for n in lengths:
                    with self.subTest(kind=kind, samples=n):
                        v = rng.integers(-3000, 3000, (n, 1 if kind == "wav" else 2))
                        path = os.path.join(d, "a.wav" if kind == "wav" else "a.iq")
                        if kind == "wav":
                            with wave.open(path, "wb") as w:
                                w.setparams((1, 2, 48000, 0, "NONE", ""))
                                w.writeframes(v.astype("<i2").tobytes())
                        else:
                            (v.astype("<i2") if kind == "ci16_le" else (v / 32768).astype("<f4")).tofile(path)
                            with open(path + ".json", "w") as f:
                                json.dump({"rate": 48000, "format": kind, "mirrored": False}, f)
                        source = rb_play.Source(path)
                        self.addCleanup(source.f.close)
                        source.peak = source.gain = 1.0

                        reader = rb_play.Reader(source)
                        reader.run()                        # in this thread: the queue holds all of so short a file
                        got = b"".join(rb_play.Player.payloads(types.SimpleNamespace(file_packets=0), reader))

                        if kind == "wav":
                            z = np.concatenate(list(source.blocks()))
                        else:
                            z = (v[:, 0] + 1j * v[:, 1]) / (32767 if kind == "ci16_le" else 32768)
                        self.assertEqual(len(z), source.samples)
                        want = rb_play.wire(np.pad(z, (0, -len(z) % PACKET)), 1.0)
                        lead, tail = silence * (LEAD + FILL), silence * TAIL
                        self.assertEqual((len(got) - len(lead) - len(tail)) // len(silence), len(want) // len(silence))
                        self.assertTrue(got == lead + want + tail, "the signal in the packets is not the file's")
                        self.assertAlmostEqual(rb_play.planned_seconds(source),
                                               (len(want) // len(silence) + LEAD + TAIL) * rb_rx.EP2_PERIOD)

    def test_24_bit_wav(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.wav")
            with wave.open(path, "wb") as w:
                w.setparams((1, 3, 48000, 0, "NONE", ""))
                w.writeframes(b"\x00\x00\x40\x00\x00\xc0\x01\x00\x00")
            source = rb_play.Source(path)
            self.addCleanup(source.f.close)
            np.testing.assert_allclose(next(source.raw()), [0.5, -0.5, 2**-23])

    def test_rest_after_a_restart_counts_from_the_start(self):
        with tempfile.TemporaryDirectory() as d:
            r = rb_play.Rest(os.path.join(d, "r"), 0.5)
            self.addCleanup(r.f.close)
            r.now = lambda: 100.0
            r.book(60)
            self.assertAlmostEqual(r.seconds_left(), 60)
            r.now = lambda: 20.0
            r.boot = "another"
            self.assertAlmostEqual(r.seconds_left(), 40)
            with self.assertRaises(rb_play.RadioError):
                rb_play.Rest(os.path.join(d, "r"), 0.5)         # one player at a time

    def test_wire_refuses_what_would_wrap_round(self):
        with self.assertRaises(rb_play.FileRefused):
            rb_play.wire(np.array([1.01 + 0j]), 1.0)


class VirtualRadio:
    """Time that runs as fast as the program allows. The Pi's clock is wrong by ppm; the radio's is right."""

    def __init__(self, ppm, lose=()):
        self.t, self.ppm, self.lose = 1.0, ppm, set(lose)
        self.n = self.seq = self.data = 0
        self.next_seq = None
        self.fpga = st.Fpga(key_delay=4800)                     # the key acts 0.1 s late
        self.rng = random.Random(1)
        self.body = bytes(3) + bytes(1021)

    def sendto(self, p, _):
        if data(p):
            seq = int.from_bytes(p[4:8], "big")
            assert self.next_seq in (None, seq)
            self.next_seq = seq + 1
            if p[11] & 1:
                self.data += 1
                self.fpga.write(self.t * 48000, PACKET)
            elif self.fpga.keyed_at is not None:
                self.fpga.unkey()

    def close(self):
        pass

    def receive(self, wait):
        due = 1.0 + (self.n + 1) * PACKET / 48000
        if due > self.t + wait:
            self.t += wait
            return []
        # Up to 2 ms late each time, and a 40 ms pause every 10 s or so.
        self.t = max(self.t, due) + self.rng.random() * 0.002 + (0.04 if self.rng.random() < 0.0003 else 0)
        got = []
        while 1.0 + (self.n + 1) * PACKET / 48000 <= self.t:
            if self.n not in self.lose:                         # lost before it was numbered: no gap
                got.append(b"\xef\xfe\x01\x06" + self.seq.to_bytes(4, "big") + self.body)
                self.seq += 1
            self.n += 1
        return got


class VirtualPlayer(rb_play.Player):
    def __init__(self, radio):
        super().__init__(types.SimpleNamespace(port=-os.getpid(), tx_freq=10_000_000, drive=0, cut_command="false"), rb_play.Stop())
        self.sock.close()
        self.sock = self.radio = radio

    def play(self, *a):
        """This is the test's own process: give back the priority and the locked memory that the player took, or every
        program that a later test starts would inherit the priority."""
        policy, priority = os.sched_getscheduler(0), os.sched_getparam(0)
        try:
            super().play(*a)
        finally:
            os.sched_setscheduler(0, policy, priority)
            ctypes.CDLL(None).munlockall()

    def now(self):
        return self.radio.t * (1 + self.radio.ppm * 1e-6)

    def receive(self, wait):
        while self.reader.is_alive() and self.reader.q.empty():     # the disk is not what is tested here
            time.sleep(0.0002)
        return self.radio.receive(wait)


class Hour(unittest.TestCase):
    def play(self, seconds, ppm, lose=()):
        """A file with nothing on the disk but its first block."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "x.iq")
            st.write_iq(path, np.full(48000, 0.5 + 0j))
            os.truncate(path, seconds * 48000 * 4)
            source = rb_play.Source(path)
            source.peak, source.report = 0.51, {}
            source.set_level(None)
            radio = VirtualRadio(ppm, lose)
            player = VirtualPlayer(radio)
            player.play(source, rb_play.planned_seconds(source))
            source.f.close()
        self.assertEqual(player.cut.state, "not needed")
        self.assertEqual(radio.data, LEAD + FILL + TAIL + -(-seconds * 48000 // PACKET))
        return player, radio.fpga

    def one_hour(self, ppm):
        self.play(5, ppm)
        before = rb_play.peak_memory_mb()
        player, fpga = self.play(3600, ppm)
        self.assertEqual((fpga.underruns, fpga.overruns, player.underruns, player.gaps), (0, 0, 0, 0))
        self.assertGreater(fpga.lowest, 300)
        self.assertLess(fpga.highest, 3600)
        self.assertEqual(player.silent, 0)
        self.assertLess(rb_play.peak_memory_mb() - before, 5)       # memory does not grow with the length

    def test_pi_clock_100_ppm_fast(self):
        self.one_hour(100)

    def test_pi_clock_100_ppm_slow(self):
        self.one_hour(-100)

    def test_the_simulation_fails_a_player_paced_by_the_pi_clock(self):
        for ppm, bad in ((100, "overruns"), (-100, "underruns")):
            f = st.Fpga()
            for i in range(700 * 48000 // PACKET):
                f.write(max(0, i - FILL) * PACKET / (1 + ppm * 1e-6), PACKET)
            self.assertGreater(getattr(f, bad), 0)

    def test_samples_lost_without_a_gap_are_made_up(self):
        # 40 packets lost one by one are 105 ms, more than the whole buffer.
        player, fpga = self.play(120, 100, lose=range(3000, 43000, 1000))
        self.assertEqual((fpga.underruns, fpga.overruns, player.underruns, player.gaps), (0, 0, 0, 0))
        self.assertAlmostEqual(player.silent, 40 * PACKET, delta=400)


if __name__ == "__main__":
    unittest.main()
