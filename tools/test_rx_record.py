"""Tests for rx_record.py with synthetic signals and a fake radio on loopback; no hardware.

Run: python3 tools/test_rx_record.py            the tests
     python3 tools/test_rx_record.py response   print the measured audio response
"""
import glob
import hashlib
import json
import math
import os
import resource
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rx_record as rr  # noqa: E402
import test_rb_rx  # noqa: E402

TOOL = os.path.join(HERE, "rx_record.py")


def level(audio, hz):
    """Amplitude of the tone at hz, by least squares."""
    w = 2 * np.pi * hz / 48000 * np.arange(len(audio))
    basis = np.stack([np.cos(w), np.sin(w)], axis=1)
    return float(np.hypot(*np.linalg.lstsq(basis, audio, rcond=None)[0]))


def response(rate, offset, hz, seconds=0.5):
    """dB from complex I/Q tone at offset + hz to 16-bit audio, through the recorder's own audio path."""
    z = 0.5 * np.exp(2j * np.pi * ((offset + hz) * np.arange(int(rate * seconds)) % rate) / rate)
    f = rr.UpperSideband(rate, offset, 0)
    a = np.concatenate([f.feed(z), f.flush()])[2400:-2400, 0].astype(float)
    # A tone that is not at its own frequency in the audio (an alias, the other sideband) is measured as power.
    amplitude = level(a, hz) if 0 < hz < 24000 else math.sqrt(2 * (a**2).mean())
    return 20 * math.log10(max(amplitude, 1e-3) / 16384)


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name

    def record(self, source, **kw):
        kw = {"min_free": 0, "file_seconds": 1, **kw}
        return rr.record(source, self.dir, rr.Stop(), **kw)

    def files(self, extension):
        """Check every file against its sidecar; return the sidecars and the joined samples."""
        metas, parts = [], []
        for path in sorted(glob.glob(f"{self.dir}/*.{extension}")):
            with open(path + ".json") as f:
                m = json.load(f)
            with open(path, "rb") as f:
                data = f.read()
            self.assertEqual(hashlib.sha256(data).hexdigest(), m["sha256"])
            if extension == "wav":
                with wave.open(path) as w:
                    self.assertEqual((w.getframerate(), w.getnchannels(), w.getsampwidth()), (48000, 1, 2))
                    self.assertEqual(w.getnframes(), m["samples"])
                    x = np.frombuffer(w.readframes(w.getnframes()), "<i2")
                self.assertEqual(len(data), 44 + 2 * len(x))
            else:
                x = np.frombuffer(data, rr.FORMATS[extension][0]).reshape(-1, 2)
            self.assertEqual(len(x), m["samples"])
            self.assertEqual(m["first_sample"], sum(k["samples"] for k in metas))
            metas.append(m)
            parts.append(x)
        self.assertEqual(glob.glob(self.dir + "/*.part"), [])
        return metas, np.concatenate(parts) if parts else None


def count(x):
    """The sample numbers in Synthetic's count."""
    u = x.astype("<u2").astype(np.int64)
    return u[:, 0] | u[:, 1] << 16


class Continuity(Base):
    def test_iq_is_exact_across_boundaries(self):
        report, code = self.record(rr.Synthetic(48000, None, 7.3, pace=False))
        metas, x = self.files("cs16")
        self.assertEqual((code, report["result"], len(metas)), (0, "input ended", 8))
        self.assertEqual([m["samples"] for m in metas], [48000] * 7 + [14400])
        np.testing.assert_array_equal(count(x), np.arange(350400))
        self.assertEqual(report["gap_count"], 0)

    def test_audio_is_exact_across_boundaries(self):
        for rate in (48000, 192000):
            with self.subTest(rate):
                seconds = 6.4
                self.setUp()
                self.record(rr.Synthetic(rate, 11234, seconds, pace=False), audio=True, offset_hz=10000)
                metas, cut = self.files("wav")
                self.assertEqual(len(metas), 7)
                self.assertEqual(len(cut), 48000 * seconds)
                self.setUp()
                self.record(rr.Synthetic(rate, 11234, seconds, pace=False), audio=True, offset_hz=10000, file_seconds=60)
                metas, whole = self.files("wav")
                self.assertEqual(len(metas), 1)
                np.testing.assert_array_equal(cut, whole)
                # And it is the right signal at the right time: audio sample k is I/Q sample k * rate / 48000.
                k = np.arange(len(cut))
                ideal = 8192 * np.cos(2 * np.pi * 1234 / 48000 * k)
                self.assertLess(np.abs(cut - ideal)[1200:-1200].max(), 5)

    def test_audio_does_not_depend_on_block_sizes(self):
        rng = np.random.default_rng(1)
        z = rng.normal(size=60001) * 0.1 + 0.1j * rng.normal(size=60001)
        one, many = rr.UpperSideband(96000, -5000, 0), rr.UpperSideband(96000, -5000, 0)
        a = np.concatenate([one.feed(z), one.flush()])
        b = np.concatenate([many.feed(p) for p in np.split(z, np.sort(rng.integers(0, 60001, 40)))] + [many.flush()])
        self.assertEqual(len(a), 30001)
        np.testing.assert_array_equal(a, b)

    def test_seconds_limit_is_exact(self):
        report, code = self.record(rr.Synthetic(48000, None, pace=False), seconds=2.5, audio=True)
        self.assertEqual((code, report["samples"], report["result"]), (0, 120000, "done"))
        self.assertEqual(len(self.files("wav")[1]), 120000)

    def test_an_existing_file_is_never_overwritten(self):
        with mock.patch.object(rr.time, "gmtime", return_value=time.gmtime(0)):
            self.record(rr.Synthetic(48000, None, 1, pace=False))
            before = self.files("cs16")[0]
            report, code = self.record(rr.Synthetic(48000, None, 1, pace=False))
        self.assertEqual(code, 5)
        self.assertIn("exists", report["result"])
        self.assertEqual(self.files("cs16")[0], before)


class Gaps(Base):
    def test_gap_is_at_the_right_sample_and_filled(self):
        # The second gap crosses the boundary at 96000.
        gaps = [(50001, 777), (95000, 2000)]
        report, _ = self.record(rr.Synthetic(48000, None, 3, gaps, pace=False), audio=True)
        metas, x = self.files("cs16")
        want = np.arange(144000)
        for at, n in gaps:
            want[at:at + n] = 0
        np.testing.assert_array_equal(count(x), want)
        self.assertEqual([[(g["sample"], g["file_sample"], g["length"]) for g in m["gaps"]] for m in metas],
                         [[], [(50001, 2001, 777), (95000, 47000, 1000)], [(96000, 0, 1000)]])
        self.assertEqual((report["gap_count"], report["gap_samples_known"]), (2, 2777))
        audio = self.files("wav")[0]
        self.assertEqual([[(g["sample"], g["length"]) for g in m["gaps"]] for m in audio],
                         [[], [(50001, 777), (95000, 1000)], [(96000, 1000)]])

    def test_unknown_and_very_long_gaps_are_reported_but_not_filled(self):
        for lost in (None, 61 * 48000):
            with self.subTest(lost):
                self.setUp()
                source = rr.Synthetic(48000)
                source.run = lambda emit, stop: (emit(source.samples(0, 1000)), emit(source.samples(5000, 6000), lost, "x"))
                report, _ = self.record(source)
                metas, x = self.files("cs16")
                self.assertEqual(len(x), 2000)
                self.assertEqual(metas[0]["gaps"], [{"sample": 1000, "file_sample": 1000, "length": lost,
                                                     "zero_filled": False, "cause": "x"}])

    def slow_write(self, live):
        """A disk that stops for a second, with a quarter of a second of buffer."""
        source, real, calls = rr.Synthetic(48000, None, 3), os.fsync, []

        def fsync(fd):
            calls.append(fd)
            if len(calls) == 1:
                time.sleep(1)
            real(fd)
        source.live = live
        with mock.patch.object(rr.os, "fsync", fsync):
            report, _ = self.record(source, buffer_seconds=0.25)
        return report, self.files("cs16")

    def test_a_live_source_that_overruns_is_reported_as_a_gap(self):
        report, (metas, x) = self.slow_write(True)
        g = [g for m in metas for g in m["gaps"]]
        self.assertGreater(len(g), 0)
        self.assertEqual(g[0]["cause"], "recorder too slow")
        want = np.arange(144000)
        for k in g:
            want[k["sample"]:k["sample"] + k["length"]] = 0
        np.testing.assert_array_equal(count(x), want)

    def test_a_piped_source_is_held_back_and_loses_nothing(self):
        report, (_, x) = self.slow_write(False)
        np.testing.assert_array_equal(count(x), np.arange(144000))
        self.assertGreater(report["input_held_back_s"], 0.3)


class Response(unittest.TestCase):
    def test_flat_from_300_to_3000(self):
        for rate, offset in ((48000, 0), (96000, -20000), (192000, 50000)):
            r = [response(rate, offset, hz) for hz in (200, *range(300, 3001, 100), 3200, 3400)]
            self.assertLess(max(r) - min(r), 0.05, rate)       # the requirement is 0.5 dB
            self.assertLess(max(map(abs, r)), 0.05, rate)

    def test_the_rest_is_stopped(self):
        for rate in (48000, 192000):
            for hz in (-300, -1800, -3000, -100, 0, 3600, 4000, 10000):
                self.assertLess(response(rate, 0, hz), -70, (rate, hz))
        for alias in (48000, -48000, 96000 - 192000):          # would land on 1800 Hz if not filtered
            self.assertLess(response(192000, 0, alias + 1800), -70, alias)


class Mirrored(Base):
    def test_flag(self):
        for source_mirrored in (False, True):
            for flag in (False, True):
                self.setUp()
                self.record(rr.Synthetic(48000, 1800, 1, pace=False, mirrored=source_mirrored),
                            audio=True, mirrored=flag)
                metas, _ = self.files("cs16")
                self.assertEqual(metas[0]["mirrored"], flag)
                a = self.files("wav")[1][2400:-2400].astype(float)
                if flag == source_mirrored:
                    self.assertAlmostEqual(level(a, 1800), 8192, delta=10)
                else:
                    self.assertLess(np.abs(a).max(), 5)


class Offset(Base):
    def test_every_iq_sidecar_says_where_the_dial_is(self):
        x = rr.Synthetic(48000).samples(0, 4800).tobytes()
        for source, extra, want in (("stdin", [], None), ("stdin", ["--audio-offset-hz", "0"], 0),
                                    ("stdin", ["--audio-offset-hz", "-10000"], -10000), ("synthetic", [], 0),
                                    ("synthetic", ["--audio-offset-hz", "5000"], 5000)):
            for audio in ([], ["--audio"]):
                with self.subTest(source=source, extra=extra, audio=audio):
                    self.setUp()
                    p = subprocess.run([sys.executable, TOOL, "--source", source, "--format", "cs16", "--seconds", "0.1",
                                        "--out-dir", self.dir, "--min-free-gb", "0.1", *extra, *audio],
                                       input=x, capture_output=True, timeout=20)
                    self.assertEqual(p.returncode, 0, p.stderr)
                    meta = self.files("cs16")[0][0]
                    self.assertIn("audio_offset_hz", meta)
                    self.assertIs(type(meta["audio_offset_hz"]), type(want))
                    self.assertEqual(meta["audio_offset_hz"], want)
                    if audio:
                        self.assertEqual(self.files("wav")[0][0]["offset_hz"], want or 0)
                    self.assertEqual(b"--audio-offset-hz not given" in p.stderr, bool(audio) and want is None)

    def test_the_sign(self):
        # The dial is 10 kHz below the centre, the signal 1 kHz above the dial.
        for mirrored in (False, True):
            self.setUp()
            self.record(rr.Synthetic(48000, -9000, 1, pace=False, mirrored=mirrored), audio=True, offset_hz=-10000)
            self.assertAlmostEqual(level(self.files("wav")[1][2400:-2400].astype(float), 1000), 8192, delta=10)
            self.assertEqual(self.files("cs16")[0][0]["audio_offset_hz"], -10000)


class Disk(Base):
    def test_not_started_below_the_minimum(self):
        with mock.patch.object(rr, "free_bytes", return_value=1e9):
            report, code = self.record(rr.Synthetic(48000), min_free=2e9)
        self.assertEqual(code, 5)
        self.assertIn("not started", report["result"])
        self.assertEqual(os.listdir(self.dir), [])

    def test_stops_cleanly_at_the_minimum_and_deletes_nothing(self):
        start = time.monotonic()
        with mock.patch.object(rr, "free_bytes", lambda d: 3e9 if time.monotonic() - start < 2 else 1e9):
            report, code = self.record(rr.Synthetic(48000, None), min_free=2e9, audio=True)
        self.assertEqual(code, 5)
        self.assertIn("less than 2.00 GB", report["result"])
        metas, x = self.files("cs16")
        self.assertGreaterEqual(len(metas), 2)
        np.testing.assert_array_equal(count(x), np.arange(len(x)))
        self.assertEqual(len(self.files("wav")[1]), len(x))

    def test_a_write_that_fails_keeps_what_was_written(self):
        # The system refuses to grow a file past 300000 bytes, in the middle of a block.
        p = subprocess.run([sys.executable, TOOL, "--source", "stdin", "--rate", "48000", "--format", "cs16",
                            "--out-dir", self.dir], input=rr.Synthetic(48000).samples(0, 240000).tobytes(),
                           capture_output=True, timeout=30,
                           preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (300000, 300000)))
        self.assertEqual(p.returncode, 5, p.stderr)
        _, x = self.files("cs16")
        self.assertGreater(len(x), 70000)
        np.testing.assert_array_equal(count(x), np.arange(len(x)))


class Command(Base):
    def start(self, *extra, **kw):
        return subprocess.Popen([sys.executable, TOOL, "--out-dir", self.dir, "--min-free-gb", "0.1", *extra],
                                stderr=subprocess.PIPE, **kw)

    def run_report(self):
        with open(glob.glob(self.dir + "/*-run.json")[0]) as f:
            return json.load(f)

    def wait_for_files(self, n):
        end = time.monotonic() + 15
        while len(glob.glob(self.dir + "/*.wav.json")) < n and time.monotonic() < end:
            time.sleep(0.02)

    def test_kill_costs_only_the_current_file(self):
        p = self.start("--source", "synthetic", "--file-seconds", "1", "--audio")
        self.wait_for_files(2)
        time.sleep(0.4)
        p.kill()
        p.wait(10)
        p.stderr.close()
        self.assertEqual(sorted(os.path.splitext(f[:-5])[1] for f in glob.glob(self.dir + "/*.part")), [".cs16", ".wav"])
        for f in glob.glob(self.dir + "/*.part"):
            os.unlink(f)
        for extension in ("cs16", "wav"):
            self.assertEqual([m["samples"] for m in self.files(extension)[0]], [48000, 48000])

    def test_sigterm_in_the_middle_of_a_file(self):
        p = self.start("--source", "synthetic", "--file-seconds", "2", "--audio")
        self.wait_for_files(1)
        time.sleep(0.7)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(10), 0, p.stderr.read())
        p.stderr.close()
        metas, x = self.files("cs16")
        self.assertEqual((len(metas), metas[0]["samples"]), (2, 96000))
        self.assertTrue(24000 < metas[1]["samples"] < 96000, metas[1]["samples"])
        np.testing.assert_array_equal(x, rr.Synthetic(48000, 1800).samples(0, len(x)))
        self.assertEqual(len(self.files("wav")[1]), len(x))
        self.assertEqual(self.run_report()["result"], "stopped by SIGTERM")

    def test_sigterm_while_stdin_is_silent(self):
        p = self.start("--source", "stdin", "--format", "cs16", stdin=subprocess.PIPE)
        data = rr.Synthetic(48000).samples(0, 10007).tobytes()
        p.stdin.write(data + b"xyz")                   # and part of one more sample
        p.stdin.flush()
        time.sleep(1.5)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(10), 0)
        p.stdin.close()
        p.stderr.close()
        np.testing.assert_array_equal(count(self.files("cs16")[1]), np.arange(10007))
        self.assertEqual(self.run_report()["source"]["odd_bytes_at_end"], 3)

    def test_live_audio_is_the_recorded_audio(self):
        p = self.start("--source", "synthetic", "--audio", "--audio-stdout", "--seconds", "2", stdout=subprocess.PIPE)
        out, _ = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 0)
        np.testing.assert_array_equal(np.frombuffer(out, "<i2"), self.files("wav")[1])
        self.assertEqual(self.run_report()["live_audio_dropped_samples"], 0)

    def reader(self, read):
        """Run for 6 s with a bad reader; the recording must be whole and all the dropped audio counted."""
        p = self.start("--source", "synthetic", "--audio", "--audio-stdout", "--seconds", "6", "--file-seconds", "2",
                       stdout=subprocess.PIPE)
        self.addCleanup(p.stderr.close)                # its few lines fit in the pipe
        start = time.monotonic()
        got = read(p)
        self.assertEqual(p.wait(20), 0)
        self.assertLess(time.monotonic() - start, 12)
        got += len(p.stdout.read()) if not p.stdout.closed else 0
        _, x = self.files("cs16")
        np.testing.assert_array_equal(x, rr.Synthetic(48000, 1800).samples(0, 288000))
        self.assertEqual(len(self.files("wav")[1]), 288000)
        r = self.run_report()
        self.assertEqual((r["gap_count"], r["input_held_back_s"]), (0, 0))
        self.assertGreater(r["live_audio_dropped_samples"], 48000)
        p.stdout.close()
        return got // 2, r["live_audio_dropped_samples"]

    def test_slow_reader(self):
        got, dropped = self.reader(lambda p: 0)        # reads nothing until the end
        # The block being written when time ran out may have been read in part, and counts as dropped.
        self.assertTrue(288000 <= got + dropped < 288000 + 3600, (got, dropped))

    def test_closed_reader(self):
        def read(p):
            p.stdout.read(20000)
            p.stdout.close()
            return 20000
        self.reader(read)

    def test_every_input_format(self):
        tone = np.exp(2j * np.pi * 1800 * np.arange(48000) / 48000)
        for name, (dtype, zero, full, low, high) in rr.FORMATS.items():
            with self.subTest(name):
                self.setUp()
                x = np.stack([tone.real, tone.imag], axis=1) * full / 2 + zero
                x = (x if name == "cf32" else x.round()).astype(dtype)
                x[100] = high                          # one clipped sample
                p = self.start("--source", "stdin", "--rate", "48000", "--format", name, "--audio", stdin=subprocess.PIPE)
                p.communicate(x.tobytes(), timeout=20)
                self.assertEqual(p.returncode, 0)
                metas, y = self.files(name)
                np.testing.assert_array_equal(x, y)
                self.assertEqual(metas[0]["clipped_samples"], 1)
                self.assertAlmostEqual(level(self.files("wav")[1][4800:-4800].astype(float), 1800), 16384, delta=100)

    def test_bad_arguments(self):
        for bad in (["--source", "stdin"], ["--source", "synthetic", "--audio", "--rate", "50000"],
                    ["--source", "synthetic", "--audio", "--audio-offset-hz", "22000"], ["--source", "radioberry"]):
            p = self.start(*bad)
            p.communicate(timeout=20)
            self.assertEqual(p.returncode, 2, bad)


class Benchmark(Base):
    def run_benchmark(self, *extra):
        return subprocess.run([sys.executable, TOOL, "--benchmark", "--out-dir", self.dir, "--min-free-gb", "0.1",
                               "--source", *extra], capture_output=True, text=True, timeout=30)

    def test_one_json_line_and_no_files(self):
        p = self.run_benchmark("synthetic", "--format", "cs24_32", "--audio", "--seconds", "2", "--buffer-seconds", "1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(p.stdout.splitlines()), 1)
        r = json.loads(p.stdout)
        self.assertEqual((r["result"], r["gap_count"], r["rate"], r["format"], r["audio"]),
                         ("done", 0, 48000, "cs24_32", True))
        self.assertAlmostEqual(r["disk_write_mb_per_s"], 0.48, delta=0.01)      # 48000 * 8 + 48000 * 2, and sidecars
        self.assertAlmostEqual(r["longest_stall_s"], 1, delta=0.3)
        self.assertTrue(0 < r["cpu_s_per_signal_s"] < 1, r)
        self.assertTrue(10 < r["peak_memory_mb"] <= r["peak_memory_full_buffer_mb"] < 500, r)
        self.assertEqual(os.listdir(self.dir), [])

    def test_opens_no_radio(self):
        self.assertEqual(self.run_benchmark("radioberry", "--freq", "10000000").returncode, 2)
        with mock.patch.object(rr, "Radioberry", side_effect=AssertionError), \
                mock.patch.object(rr.rb_rx.Receiver, "send", side_effect=AssertionError):
            r, code = rr.benchmark(self.dir, rr.Stop(), 48000, "cs16", 600, 0.5, False, 0, 0.5, lambda text: None)
        self.assertEqual((r["result"], code), ("done", 0))

    def test_a_stall_shorter_than_the_figure_loses_nothing(self):
        r, _ = rr.benchmark(self.dir, rr.Stop(), 48000, "cs16", 600, 0.5, False, 0, 1, lambda text: None)
        for change, lossless in ((-0.2, True), (0.3, False)):
            real, calls = rr.Rolling.put, []

            def put(rolling, data):
                calls.append(1)
                if len(calls) == 1:
                    time.sleep(r["longest_stall_s"] + change)
                real(rolling, data)
            with mock.patch.object(rr.Rolling, "put", put):
                report, _ = self.record(rr.BenchmarkSource(48000, "cs16", 2), buffer_seconds=1)
            self.assertEqual(report["gap_count"] == 0, lossless, (change, report["gap_count"]))


class FakeRadioRun(Command):
    """The real client code against test_rb_rx.FakeRadio: a simulated radio, not a Radioberry."""

    def run_radio(self, *extra, code=0, **kw):
        r = test_rb_rx.FakeRadio(**kw)
        r.start()
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        p = self.start("--source", "radioberry", "--port", str(r.port), "--freq", "10000000", *extra)
        _, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, code, err)
        time.sleep(0.05)
        for q in r.received:
            self.assertEqual((q[11] | q[523]) & 1, 0)
            self.assertFalse(any(q[16:520]) or any(q[528:1032]))
        self.assertEqual(r.received[-1][:4], b"\xef\xfe\x04\x00")
        return r

    def test_mirrored_tone_lost_packets_and_boundaries(self):
        # -1800 Hz from a mirrored radio is a signal 1800 Hz above the set frequency.
        self.run_radio("--seconds", "4", "--file-seconds", "1", "--audio", tone_hz=-1800.0, drop=(50, 51, 500))
        metas, x = self.files("cs24_32")
        self.assertEqual((len(metas), len(x)), (4, 192000))
        self.assertEqual([(g["sample"], g["length"]) for m in metas for g in m["gaps"]], [(6300, 252), (63000, 126)])
        self.assertTrue(metas[0]["mirrored"])
        self.assertEqual([m["audio_offset_hz"] for m in metas], [0] * 4)
        n = np.arange(192000)
        want = np.stack([np.cos(2 * np.pi * 1800 / 48000 * n), -np.sin(2 * np.pi * 1800 / 48000 * n)], axis=1) * 2**21
        want[6300:6552] = want[63000:63126] = 0
        self.assertLessEqual(np.abs(x - want).max(), 1)
        self.assertAlmostEqual(level(self.files("wav")[1][70000:-2400].astype(float), 1800), 8192, delta=10)

    def test_radio_that_never_sends(self):
        self.run_radio(code=2, silent=True)

    def test_key_input(self):
        self.run_radio(code=3, key=1)


# The inherited tests need to run only once.
for _name in dir(Command):
    if _name.startswith("test_"):
        setattr(FakeRadioRun, _name, None)


class ClockTest(unittest.TestCase):
    def test_drift_and_steps(self):
        c = rr.Clock(48000)
        for s in range(0, 1001, 5):                    # the source is 10 ppm fast; the clock is set 2 s on at 500 s
            c.mark(round(s * 48000 * 1.00001), 1e9 + s + (2 if s > 500 else 0), 50 + s)
        r = c.report()
        self.assertAlmostEqual(r["drift_ppm"], 10, delta=0.1)
        self.assertAlmostEqual(r["clock_steps_s"], 2, places=3)
        self.assertEqual(c.utc(c.end - 48000), rr.utc(1e9 + 1001))


def print_response():
    points = [50, 100, 200, 300, 600, 1000, 1800, 2400, 2700, 3000, 3200, 3400, 3500, 3600]
    setups = ((48000, 0), (96000, -20000), (192000, 50000))
    print("| Audio, Hz | " + " | ".join(f"{r // 1000} kHz, offset {o}" for r, o in setups) + " |")
    for hz in points:
        print(f"| {hz} | " + " | ".join(f"{response(r, o, hz):.2f}" for r, o in setups) + " |")
    for r, o in setups:
        v = [response(r, o, hz) for hz in range(300, 3001, 25)]
        lower = max(response(r, o, hz) for hz in range(-3600, 1, 100))
        above = max(response(r, o, hz) for hz in range(3600, 12001, 200))
        print(f"{r}: 300-3000 Hz every 25 Hz: {min(v):+.4f} to {max(v):+.4f} dB; "
              f"worst -3600 to 0 Hz {lower:.1f} dB; worst 3600 to 12000 Hz {above:.1f} dB")


if __name__ == "__main__":
    if sys.argv[1:] == ["response"]:
        print_response()
    else:
        unittest.main()
