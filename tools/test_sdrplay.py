"""Tests for sdrplay/sdrplay_iq and rx_record.py --source sdrplay, against a FAKE SDRplay library; no hardware, no API.

Run: python3 tools/test_sdrplay.py            the tests (needs make and a C compiler)
     python3 tools/test_sdrplay.py response   print the measured filter response
     python3 tools/test_sdrplay.py cost       print the processor time of the filter plans that were compared
"""
import collections
import functools
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rx_record as rr  # noqa: E402
import test_rx_record as base  # noqa: E402

PLANS = {48000: (2112000, 44), 96000: (2112000, 22), 192000: (2304000, 12)}      # input rate, decimation
SANITIZE = "-O1 -g -fsanitize=address,undefined -fno-sanitize-recover=all"
LOST = "samples lost before the program"


@functools.lru_cache
def build(flags="-O3"):
    """Directory with sdrplay_iq_fake and iq_bench; a compiler warning is a failure."""
    d = tempfile.TemporaryDirectory()
    build.keep = getattr(build, "keep", []) + [d]
    subprocess.run(["make", "-s", "-C", f"{HERE}/sdrplay", "fake", f"OUT={d.name}", f"CFLAGS={flags} -Werror"], check=True)
    return d.name


def noise(rate):
    """One second of the fake receiver's signal, as (n, 2) int16."""
    v = np.arange(2 * rate, dtype=np.uint64).astype("<u4") * np.uint32(2654435761)
    v = (v ^ v >> np.uint32(15)) * np.uint32(2246822519)
    return ((v ^ v >> np.uint32(13)).view("<i4") >> 18).astype("<i2").reshape(-1, 2)


def filtered(x, rate, fmt="cs24_32", plan=""):
    """x through the program's own filter, by the benchmark tool."""
    out = subprocess.run([build() + "/iq_bench", "filter", str(rate), plan, fmt], input=x.astype("<i2").tobytes(),
                         stdout=subprocess.PIPE, check=True).stdout
    return np.frombuffer(out, rr.FORMATS[fmt][0]).reshape(-1, 2)


@functools.lru_cache
def reference(rate, fmt="cs24_32"):
    """What a receiver without loss gives: the start (1 s), then a second that repeats without end."""
    x = filtered(np.tile(noise(PLANS[rate][0]), (3, 1)), rate, fmt)
    return x[:rate], x[rate:2 * rate]


def expected(rate, first, end, fmt="cs24_32"):
    start, again = reference(rate, fmt)
    k = np.arange(first, end)
    return np.where((k < rate)[:, None], start[k % rate], again[k % rate])


class Program:
    """sdrplay_iq with the fake library, run without the recorder."""

    def __init__(self, *extra, sanitize=True, env=None, freq=10000000):
        self.r, w = os.pipe()
        self.log = tempfile.NamedTemporaryFile("r")
        self.p = subprocess.Popen(
            [build(SANITIZE if sanitize else "-O3") + "/sdrplay_iq_fake", "--freq", str(freq), "--events-fd", str(w), *extra],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, pass_fds=(w,),
            env={**os.environ, "FAKE_LOG": self.log.name, **(env or {})})
        os.close(w)

    def end(self):
        """Read everything: samples as bytes, events, stderr, exit code."""
        out, err = self.p.communicate(timeout=60)
        with os.fdopen(self.r, "rb") as f:
            events = [json.loads(line) for line in f]
        return out, events, err.decode(), self.p.returncode

    def settings(self):
        return {k: float(v) for k, v in (line.split() for line in self.log)}


def rebuild(data, events, fmt="cs24_32"):
    """The stream with its gaps put back: samples and a mask of those that were received."""
    x = np.frombuffer(data, rr.FORMATS[fmt][0]).reshape(-1, 2)
    end = next(e["sample"] for e in events if e["event"] == "end")
    have = np.ones(end, bool)
    for e in events:
        if e["event"] == "gap":
            have[e["sample"]:e["sample"] + e["length"]] = False
    whole = np.zeros((end, 2), x.dtype)
    whole[have] = x                                        # also checks the count
    return whole, have


class Continuity(unittest.TestCase):
    def test_every_rate_is_bit_exact(self):
        for rate, (fs, d) in PLANS.items():
            for fmt in ("cs24_32", "cs16"):
                with self.subTest(rate=rate, fmt=fmt):
                    out, events, err, code = Program("--rate", str(rate), "--format", fmt, sanitize=False, env={
                        "FAKE_SPEED": "5", "FAKE_SCRIPT": f"remove@{4 * fs + 5}:0"}).end()
                    self.assertEqual((code, [e["event"] for e in events]), (1, ["start", "end"]), err)
                    x = np.frombuffer(out, rr.FORMATS[fmt][0]).reshape(-1, 2)
                    self.assertEqual(len(x), 4 * rate + 1)
                    np.testing.assert_array_equal(x[:-rate // 100], expected(rate, 0, len(x) - rate // 100, fmt))

    def test_long_run_over_a_natural_wrap(self):
        """36 minutes of signal, fast: the 32-bit sample number wraps after 33.9 minutes."""
        rate, (fs, _) = 48000, PLANS[48000]
        seconds = 2160
        self.assertGreater(seconds * fs, 2**32)
        p = Program("--buffer-seconds", "60", sanitize=False,
                    env={"FAKE_SPEED": "70", "FAKE_SCRIPT": f"remove@{seconds * fs}:0"})
        again = np.tile(reference(rate)[1], (2, 1))
        at, held = 0, b""
        while data := p.p.stdout.read(8 * rate):
            x = np.frombuffer(data, "<i4").reshape(-1, 2)
            if at and at + len(x) < seconds * rate:        # the first second and the last differ by the filter's ends
                self.assertTrue(np.array_equal(x, again[at % rate:at % rate + len(x)]), at)
            at += len(x)
        out, events, err, code = p.end()
        self.assertEqual([e["event"] for e in events], ["start", "end"], err)
        self.assertEqual((at, events[-1]["sample"]), (seconds * rate, seconds * rate))

    def test_no_data_race(self):
        try:
            build("-O1 -g -fsanitize=thread")
        except subprocess.CalledProcessError:
            self.skipTest("no thread sanitizer here")
        with unittest.mock.patch(f"{__name__}.SANITIZE", "-O1 -g -fsanitize=thread"):
            p = Program(env={"FAKE_SCRIPT": "lose@1000000:5000,overload@1100000:1,reset@2000000:0"})
            samples = threading.Thread(target=lambda: collections.deque(iter(lambda: p.p.stdout.read(65536), b""), 0))
            samples.start()                                 # reads and forgets them, so that the program goes on
            stuck = threading.Timer(300, p.p.kill)          # only against a program that hangs; it fails the test
            stuck.start()
            events = []
            with os.fdopen(p.r) as f:
                for line in f:                              # the sanitizer is slow on a Pi: wait for the event, not for a time
                    events.append(json.loads(line))
                    if events[-1]["event"] == "reset":
                        p.p.terminate()
            err, code = p.p.stderr.read().decode(), p.p.wait()
            stuck.cancel()
            samples.join()
            p.p.stdout.close()
            p.p.stderr.close()
        self.assertEqual(code, 0, err)
        self.assertNotIn("WARNING: ThreadSanitizer", err)
        self.assertIn("reset", [e["event"] for e in events])


class Losses(unittest.TestCase):
    def check(self, rate, script, first=0, **kw):
        fs, d = PLANS[rate]
        env = {"FAKE_SCRIPT": script + f",remove@{3 * fs}:0", "FAKE_FIRST": str(first), "FAKE_SPEED": "1"}
        out, events, err, code = Program("--rate", str(rate), env=env, **kw).end()
        self.assertEqual(code, 1, err)
        self.assertNotIn("Sanitizer", err)
        self.assertNotIn("runtime error", err)
        return out, events

    def test_known_gaps_at_every_rate(self):
        for rate, (fs, d) in PLANS.items():
            with self.subTest(rate):
                # One sample; a few; more than the filter holds; and one across the 32-bit wrap.
                losses = [(100003, 1), (500000, 777), (1000001, 100000), (2000000, 60001)]
                script = ",".join(f"lose@{a}:{n}" for a, n in losses)
                out, events = self.check(rate, script, first=2**32 - 2030000)
                got = [(e["sample"], e["length"], e["cause"]) for e in events if e["event"] == "gap"]
                self.assertEqual(got, [(a // d, -(-(a + n) // d) - a // d, LOST) for a, n in losses])
                x, have = rebuild(out, events)
                self.assertEqual(len(x), 3 * rate)
                want = expected(rate, 0, 3 * rate)
                near = ~have                               # the filter mixes zeros in, this far from a gap
                for _ in range(30):
                    near = near | np.roll(near, 1) | np.roll(near, -1)
                near[-60:] = True
                np.testing.assert_array_equal(x[~near], want[~near])
                self.assertLess(near.mean(), 0.05)

    def test_wrap_alone_is_no_gap(self):
        out, events = self.check(48000, "overload@1:1", first=2**32 - 1000000)
        self.assertEqual([e["event"] for e in events], ["start", "overload", "end"])
        self.assertEqual(len(out), 3 * 48000 * 8)

    def test_reset_and_numbers_that_go_back(self):
        out, events = self.check(48000, "reset@1000010:7,back@2000000:500")
        self.assertEqual([(e["event"], e.get("sample"), e.get("length"), e.get("cause")) for e in events[1:-1]],
                         [("reset", 22728, None, None), ("gap", 22728, None, "stream reset"),
                          ("gap", 22728 + (2000000 - 1000010 + 43) // 44, None, "sample numbers jumped")])
        # What came before the reset is all there.
        x = np.frombuffer(out, "<i4").reshape(-1, 2)
        np.testing.assert_array_equal(x[:22700], expected(48000, 0, 22700))

    def test_overload_is_reported_and_answered(self):
        p = Program(env={"FAKE_SCRIPT": "overload@1000000:1,overload@1500000:0,remove@2112000:0"})
        _, events, err, _ = p.end()
        self.assertEqual([(e["event"], e.get("on")) for e in events[1:-1]], [("overload", True), ("overload", False)])
        for e, at in zip(events[1:], (1000000, 1500000)):
            self.assertLessEqual(abs(e["sample"] - at / 44), 100)
        self.assertEqual(p.settings()["acks"], 2)

    def test_slow_reader_does_not_block_the_callback(self):
        p = Program("--buffer-seconds", "1", env={"FAKE_SCRIPT": f"remove@{4 * 2112000}:0"})
        time.sleep(2.7)                                    # reads nothing: 1 s of buffer and the pipe fill up
        out, events, err, _ = p.end()
        gaps = [e for e in events if e["event"] == "gap"]
        self.assertEqual({g["cause"] for g in gaps}, {"output too slow"}, err)
        self.assertGreater(sum(g["length"] for g in gaps), 24000)
        x, have = rebuild(out, events)
        self.assertEqual(len(x), 4 * 48000)
        np.testing.assert_array_equal(x[:-60][have[:-60]], expected(48000, 0, len(x) - 60)[have[:-60]])
        self.assertLess(p.settings()["longest_callback_s"], 0.1)


class Ends(unittest.TestCase):
    def test_sigterm(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            p = Program()
            threading.Timer(1.2, p.p.send_signal, [number]).start()
            out, events, err, code = p.end()
            self.assertEqual(code, 0, err)
            self.assertEqual({k: events[-1][k] for k in ("event", "ok", "reason")}, {"event": "end", "ok": True, "reason": "stopped"})
            self.assertEqual(len(out), 8 * events[-1]["sample"])
            s = p.settings()
            self.assertEqual((s["released"], s["closed"]), (1, 1))

    def test_removed_and_silent_receiver(self):
        for script, reason in (("remove@1000000:0", "the receiver was removed"), ("unplug@1000000:0", "no samples from the receiver")):
            p = Program(env={"FAKE_SCRIPT": script})
            out, events, err, code = p.end()
            self.assertEqual((code, events[-1]["reason"], events[-1]["ok"]), (1, reason, False), err)
            self.assertEqual(len(out) // 8, -(-1000000 // 44))
            self.assertEqual(p.settings()["closed"], 1)

    def test_reader_closes(self):
        p = Program()
        p.p.stdout.read(1000)
        p.p.stdout.close()
        self.assertEqual(p.p.wait(15), 1)
        self.assertIn(b"the reader closed", p.p.stderr.read())
        p.p.stderr.close()
        os.close(p.r)

    def test_api_that_hangs_on_closing(self):
        p = Program(env={"FAKE_HANG": "1", "FAKE_SCRIPT": "remove@2112000:0"})
        out, events, err, code = p.end()
        self.assertEqual((code, len(out)), (1, 48000 * 8))
        self.assertIn("did not close", err)

    def test_api_problems(self):
        for env, text in (({"FAKE_NO_SERVICE": "1"}, "service running"), ({"FAKE_VERSION": "3.07"}, "build again"),
                          ({"FAKE_SERIALS": ""}, "no free SDRplay receiver")):
            out, events, err, code = Program(env=env).end()
            self.assertEqual((code, out, events), (1, b"", []))
            self.assertIn(text, err)


class Settings(unittest.TestCase):
    def run_one(self, hwver, *extra, freq=10000000, serials="FAKE0000001234"):
        p = Program(*extra, freq=freq, env={"FAKE_HWVER": str(hwver), "FAKE_SERIALS": serials, "FAKE_SCRIPT": "remove@50000:0"})
        _, events, err, code = p.end()
        self.assertNotIn("Sanitizer", err)
        return p.settings(), events, err, code

    def test_common_settings(self):
        for rate, (fs, _) in PLANS.items():
            for hwver in (2, 4, 7, 1, 255, 3, 6, 99):
                s, events, err, _ = self.run_one(hwver, "--rate", str(rate), "--tuner-offset-hz", "-7000")
                want = {"fs": fs, "rf": 9993000, "if": 0, "lna": 3, "gr": 40, "agc": 0, "api_decimation": 0,
                        "bw": 300 if rate == 192000 else 200}
                self.assertEqual({k: s[k] for k in want}, want, err)
                self.assertEqual(events[0]["audio_offset_hz"], 7000)
                self.assertIn("--audio-offset-hz 7000", err)
                self.assertEqual("only the common settings" in err, hwver not in (2, 4, 7))

    def test_antennas(self):
        for hwver, antenna, want in ((2, "A", (5, 0)), (2, "B", (6, 0)), (2, "HiZ", (5, 1)), (4, "A", 0), (4, "B", 1),
                                     (4, "C", 2), (7, "A", 0), (7, "B", 1), (7, "C", 2), (4, None, 0), (2, None, (5, 0))):
            s, events, err, _ = self.run_one(hwver, *(["--antenna", antenna] if antenna else []))
            self.assertEqual((s["rsp2_antenna"], s["rsp2_port"]) if hwver == 2 else s["dx_antenna"], want, err)
            self.assertEqual(s["rsp2_bias" if hwver == 2 else "dx_bias"], 0)
            self.assertEqual(events[0]["antenna"], antenna or "A")
        for hwver, antenna, text in ((2, "C", "A, B and HiZ"), (4, "HiZ", "A, B and C"), (7, "HiZ", "A, B and C"),
                                     (255, "A", "not supported for this model")):
            s, events, err, code = self.run_one(hwver, "--antenna", antenna)
            self.assertEqual((code, events), (1, []))
            self.assertNotIn("fs", s)                      # never started
            self.assertIn(text, err)

    def test_gain_limits(self):
        # The limit depends on the tuner's frequency, 10 kHz above freq: 11990000 is exactly 12 MHz.
        for hwver, antenna, freq, most in ((2, "A", 10000000, 8), (2, "B", 10000000, 8), (2, "HiZ", 10000000, 4),
                                           (4, "A", 10000000, 18), (4, "B", 20000000, 19), (7, "C", 10000000, 18),
                                           (7, "C", 20000000, 19), (4, "A", 11990000, 18), (4, "A", 11990001, 19),
                                           (7, "A", 11990000, 18), (7, "A", 11990001, 19), (4, "A", 49990000, 19)):
            s, _, err, _ = self.run_one(hwver, "--antenna", antenna, "--lna-state", str(most), freq=freq)
            self.assertEqual(s["lna"], most, err)
            s, events, err, code = self.run_one(hwver, "--antenna", antenna, "--lna-state", str(most + 1), freq=freq)
            self.assertEqual((code, events, "fs" in s), (1, [], False))
            self.assertIn(f"0 to {most}", err)

    def test_choice_of_receiver_and_what_is_printed(self):
        two = "FAKE0000001234,FAKE0000005678"
        self.assertEqual(self.run_one(4, "--serial", "5678", serials=two)[1][0]["event"], "start")
        for extra, text in ((), "choose with --serial"), (("--serial", "99"), "no receiver has"):
            _, events, err, code = self.run_one(4, *extra, serials=two)
            self.assertEqual((code, events), (1, []))
            self.assertIn(text, err)
            self.assertIn("ends in 5678", err)
        _, events, err, _ = self.run_one(4, "--serial", "FAKE0000001234", freq=12345678)
        for secret in ("FAKE0000001234", "12345678", "12355678", "12.34"):
            self.assertNotIn(secret, err + json.dumps(events))

    def test_bad_arguments(self):
        for bad in ([], ["--rate", "50000"], ["--tuner-offset-hz", "0"], ["--tuner-offset-hz", "16000"], ["--antenna", "X"],
                    ["--if-gain-reduction", "19"], ["--if-gain-reduction", "60"], ["--format", "cf32"], ["x"],
                    ["--freq", "987654321"], ["--events-fd", "77"]):
            q = subprocess.run([build(SANITIZE) + "/sdrplay_iq_fake", *(["--freq", "10000000"] if bad else []), *bad],
                               capture_output=True, text=True, timeout=10)
            self.assertEqual((q.returncode, q.stdout), (2, ""), bad)
            self.assertNotIn("987654321", q.stderr)


class Build(unittest.TestCase):
    def test_without_the_api_it_fails_with_a_clear_message(self):
        with tempfile.TemporaryDirectory() as d:
            for inc in (d, f"{HERE}/sdrplay/fake"):        # nothing there; and the test double must be refused
                q = subprocess.run(["make", "-C", f"{HERE}/sdrplay", f"OUT={d}/out", f"SDRPLAY_INC={inc}", f"SDRPLAY_LIB={d}"],
                                   capture_output=True, text=True)
                self.assertNotEqual(q.returncode, 0)
                self.assertIn("The SDRplay API (version 3) was not found", q.stderr)
                self.assertFalse(os.path.exists(d + "/out/sdrplay_iq"))


# ---- through the recorder

class Recorder(base.Command):
    def go(self, *extra, script="", code=0, speed=1, sanitize=True, seconds=60):
        env = {**os.environ, "FAKE_SCRIPT": script, "FAKE_SPEED": str(speed)}
        p = self.start("--source", "sdrplay", "--freq", "10000000", "--sdrplay-program",
                       build(SANITIZE if sanitize else "-O3") + "/sdrplay_iq_fake", *extra, env=env)
        _, err = p.communicate(timeout=seconds)
        self.assertEqual(p.returncode, code, err)
        self.assertNotIn(b"Sanitizer", err)
        return self.run_report(), err.decode()

    def test_gaps_in_the_sidecars_and_one_across_a_boundary(self):
        # The second loss covers output samples 47000 to 49000; files are cut at 48000.
        report, _ = self.go("--file-seconds", "1", "--seconds", "3", "--audio", "--audio-offset-hz", "-10000",
                            script=f"lose@{44 * 20000}:{44 * 123},lose@{44 * 47000}:{44 * 2000},overload@{44 * 100000}:1")
        metas, x = self.files("cs24_32")
        self.assertEqual([[(g["sample"], g["file_sample"], g["length"], g["zero_filled"], g["cause"]) for g in m["gaps"]]
                          for m in metas],
                         [[(20000, 20000, 123, True, LOST), (47000, 47000, 1000, True, LOST)], [(48000, 0, 1000, True, LOST)], []])
        self.assertEqual((report["samples"], report["result"], report["gap_samples_known"]), (144000, "done", 2123))
        self.assertEqual(report["source"]["overloads"], 1)
        self.assertEqual(report["source"]["receiver"]["model"], "RSPdx")
        want = expected(48000, 0, 144000)
        for a, b in ((0, 19970), (20153, 46970), (49030, 144000)):
            np.testing.assert_array_equal(x[a:b], want[a:b])
        self.assertFalse(x[20000:20123].any() or x[47000:49000].any())
        self.assertEqual(len(self.files("wav")[1]), 144000)
        self.assertNotIn("10000000", json.dumps(report))

    def test_audio_made_later_from_the_iq_and_its_sidecar_alone(self):
        """The default tuner offset, one loss, two files; only what the I/Q sidecars say is used for the second run."""
        report, _ = self.go("--file-seconds", "1", "--seconds", "2", "--audio", script=f"lose@{44 * 20000}:{44 * 123}")
        self.assertEqual(report["audio_offset_hz"], -10000)
        self.assertEqual(self.files("wav")[0][0]["offset_hz"], -10000)
        live, (metas, x) = self.files("wav")[1], self.files("cs24_32")
        self.assertEqual([m["audio_offset_hz"] for m in metas], [-10000, -10000])
        self.assertGreater(np.abs(live).max(), 100)        # there is a signal

        def later(offset):
            self.setUp()                                   # an empty directory
            p = self.start("--source", "stdin", "--rate", str(metas[0]["rate"]), "--format", metas[0]["format"],
                           "--mirrored", "yes" if metas[0]["mirrored"] else "no", "--audio", "--audio-offset-hz", str(offset),
                           stdin=subprocess.PIPE)
            _, err = p.communicate(x.tobytes(), timeout=20)
            self.assertEqual(p.returncode, 0, err)
            return self.files("wav")[1]
        np.testing.assert_array_equal(later(metas[0]["audio_offset_hz"]), live)
        self.assertFalse(np.array_equal(later(0), live))

    def test_offset_is_in_the_sidecar_without_audio(self):
        for extra, want in ((), -10000), (("--audio-offset-hz", "-10000"), -10000), (("--tuner-offset-hz", "-7000"), 7000):
            self.setUp()
            self.go("--seconds", "0.5", *extra)
            self.assertEqual(self.files("cs24_32")[0][0]["audio_offset_hz"], want)

    def test_offset_that_does_not_agree_is_refused(self):
        p = self.start("--source", "sdrplay", "--freq", "10000000", "--sdrplay-program", self.dir + "/none", "--audio-offset-hz", "0")
        _, err = p.communicate(timeout=20)
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"--audio-offset-hz 0 does not agree", err)
        # And if the start message says something else than expected: nothing recorded, the receiver released.
        with tempfile.NamedTemporaryFile("r") as log, unittest.mock.patch.dict(os.environ, FAKE_LOG=log.name):
            source = rr.Sdrplay(build(SANITIZE) + "/sdrplay_iq_fake", 48000, "cs24_32", ["--freq", "10000000"], 10000)
            report, code = self.record(source, audio=True)
            self.assertEqual(code, 2)
            self.assertIn("--audio-offset-hz 10000 does not agree with the receiver's tuning, which puts the dial at -10000",
                          report["result"])
            self.assertIn("released 1", log.read())
        self.assertEqual(os.listdir(self.dir), [])

    def test_reset_gives_a_gap_of_unknown_length(self):
        self.go("--seconds", "1.5", script="reset@1056000:0")
        gaps = self.files("cs24_32")[0][0]["gaps"]
        self.assertEqual([(g["sample"], g["length"], g["zero_filled"]) for g in gaps], [(24000, None, False)])

    def test_receiver_removed(self):
        report, _ = self.go("--file-seconds", "1", "--audio", script="remove@4224000:0", code=2)
        self.assertIn("the receiver was removed", report["result"])
        x = self.files("cs24_32")[1]
        self.assertEqual((len(x), len(self.files("wav")[1])), (96000, 96000))

    def test_program_killed(self):
        p = self.start("--source", "sdrplay", "--freq", "10000000", "--sdrplay-program", build() + "/sdrplay_iq_fake",
                       "--audio", "--file-seconds", "1")
        self.wait_for_files(1)
        child = subprocess.run(["pgrep", "-P", str(p.pid)], capture_output=True, text=True).stdout.split()
        self.assertEqual(len(child), 1)
        os.kill(int(child[0]), signal.SIGKILL)
        _, err = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 2, err)
        self.assertIn("exit code -9", self.run_report()["result"])
        self.assertGreaterEqual(len(self.files("cs24_32")[0]), 1)

    def test_program_missing(self):
        p = self.start("--source", "sdrplay", "--freq", "10000000", "--sdrplay-program", self.dir + "/none")
        _, err = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 2)
        self.assertIn(b"FileNotFoundError", err)

    def test_sigterm_and_sigint_keep_what_was_received(self):
        for number in (signal.SIGTERM, signal.SIGINT):
            self.setUp()
            p = self.start("--source", "sdrplay", "--freq", "10000000", "--sdrplay-program", build(SANITIZE) + "/sdrplay_iq_fake",
                           "--audio", "--file-seconds", "1", start_new_session=True)
            self.wait_for_files(1)
            time.sleep(0.4)
            os.killpg(p.pid, number)                       # as a terminal does
            _, err = p.communicate(timeout=15)
            self.assertEqual(p.returncode, 0, err)
            self.assertEqual(self.run_report()["result"], f"stopped by {signal.Signals(number).name}")
            x = self.files("cs24_32")[1]
            np.testing.assert_array_equal(x[:-60], expected(48000, 0, len(x) - 60))
            self.assertIn(b"sdrplay_iq: stopped", err)

    def test_192_khz_cs16(self):
        self.go("--rate", "192000", "--format", "cs16", "--seconds", "2", sanitize=False)
        np.testing.assert_array_equal(self.files("cs16")[1], expected(192000, 0, 384000, "cs16"))

    def test_bad_arguments(self):
        for bad in ([], ["--freq", "1", "--rate", "50000"], ["--freq", "1", "--format", "cf32"]):
            p = self.start("--source", "sdrplay", *bad)
            p.communicate(timeout=20)
            self.assertEqual(p.returncode, 2, bad)


for _name in dir(base.Command):                            # the inherited tests run in test_rx_record.py
    if _name.startswith("test_") and getattr(Recorder, _name) is getattr(base.Command, _name):
        setattr(Recorder, _name, None)


# ---- the filter

def impulse_response(rate, plan="", d=None, fs=None):
    """The whole filter at the input rate: one impulse for each position relative to the output samples."""
    fs, d = (fs, d) if d else PLANS[rate]
    apart = 100 * d                                        # longer than the filter
    x = np.zeros((apart * (d + 1), 2), "<i2")
    at = np.arange(1, d + 1) * apart + np.arange(d)
    x[at, 0], x[at, 1] = 32767, -32767
    y = filtered(x, rate, plan=plan)[:, 0] / 256 / 32767
    h = np.zeros(100 * d)
    for j in range(d):                                     # output k holds h[k * d - at]
        k = np.arange(100 * (j + 1) - 49, 100 * (j + 1) + 50)
        h[k * d - at[j] + 50 * d] = y[k]
    return h, fs, d


def measure(rate, plan="", d=None, fs=None):
    """Worst figures over the band the audio can be in, from the impulse response, every 100 Hz or closer."""
    h, fs, d = impulse_response(rate, plan, d, fs)
    n = fs // 100 * (1 + 100 * d * 100 // fs)
    level = 20 * np.log10(np.abs(np.fft.fft(h, n)) + 1e-12)
    f = np.fft.fftfreq(n, 1 / fs)
    edge = 0.4 * rate
    inside = np.abs(f) <= edge
    folded = np.abs((f + rate / 2) % rate - rate / 2)
    alias = (folded <= edge) & ~inside
    audio = (f >= -10000) & (f <= -10000 + 3600)
    audio_alias = ((f + rate / 2) % rate - rate / 2 >= -10000) & ((f + rate / 2) % rate - rate / 2 <= -6400) & ~audio
    return {"ripple_audio": (level[audio].min(), level[audio].max()), "ripple": (level[inside].min(), level[inside].max()),
            "alias": level[alias].max(), "alias_audio": level[audio_alias].max()}


def tone(rate, hz):
    """Level of a tone at hz after the filter, in dB, wherever it lands."""
    fs, d = PLANS[rate]
    n = np.arange(fs // 2)
    z = 30000 * np.exp(2j * np.pi * (n * hz % fs) / fs)
    y = filtered(np.stack([z.real, z.imag], axis=1).round(), rate)[200:-200].astype(float) / 256
    k = np.arange(len(y)) + 200
    return 20 * np.log10(abs(((y[:, 0] + 1j * y[:, 1]) * np.exp(-2j * np.pi * (k * hz % rate) / rate)).mean()) / 30000 + 1e-9)


class Filter(unittest.TestCase):
    def test_requirements(self):
        for rate, (fs, d) in PLANS.items():
            m = measure(rate)
            self.assertLess(max(map(abs, m["ripple"])), 0.1, rate)
            self.assertLess(max(m["alias"], m["alias_audio"]), -80, rate)
            for hz in (-10000, -6400, 0.4 * rate):         # the same by tones
                self.assertLess(abs(tone(rate, hz)), 0.1)
            for hz in (rate - 10000, -10000 - rate, 5 * rate - 6400, fs // 2 - 10000 if d % 2 == 0 else rate - 6400):
                self.assertLess(tone(rate, hz), -80, (rate, hz))

    def test_benchmark_prints_one_json_line(self):
        for rate in PLANS:
            q = subprocess.run([build() + "/iq_bench", "bench", str(rate), "", "5"], capture_output=True, text=True, check=True)
            self.assertEqual(q.stdout.count("\n"), 1)
            r = json.loads(q.stdout)
            self.assertEqual((r["output_rate"], r["input_rate"]), (rate, PLANS[rate][0]))
            self.assertGreater(r["cpu_s_per_signal_s"], 0)


def print_response():
    print("| Output rate | Audio band, dB | All of ±0.4 × rate, dB | Aliases into the audio band | Into ±0.4 × rate |")
    print("|---|---|---|---|---|")
    for rate in PLANS:
        m = measure(rate)
        print(f"| {rate} | {m['ripple_audio'][0]:+.4f} to {m['ripple_audio'][1]:+.4f} | {m['ripple'][0]:+.4f} to "
              f"{m['ripple'][1]:+.4f} | {m['alias_audio']:.1f} dB | {m['alias']:.1f} dB |")
    for rate in PLANS:
        print(f"{rate}, tones, dB:", ", ".join(f"{hz}: {tone(rate, hz):.3f}" for hz in (-10000, -8200, -6400, rate - 10000, rate - 6400)))


COMPARED = {48000: ("44", "11,4", "a11,4", "48", "8,6", "a8,6", "a8,3,2", "a16,3"), 96000: ("22", "11,2", "a11,2", "24", "8,3", "a8,3"),
            192000: ("11", "12", "4,3", "a4,3", "a2,6", "a2,3,2")}


def print_cost():
    """Best of five short runs each: other load on the machine only adds."""
    print("| Output rate | Plan | Input rate | Taps | Million multiplications/s | Processor s per s | Worst alias, dB |\n|" + "---|" * 7)
    for rate, plans in COMPARED.items():
        for plan in plans:
            runs = [json.loads(subprocess.run([build() + "/iq_bench", "bench", str(rate), plan, "20"], capture_output=True,
                                              check=True).stdout) for _ in range(5)]
            r = min(runs, key=lambda q: q["cpu_s_per_signal_s"])
            d = int(np.prod([int(k) for k in re.findall(r"\d+", plan)]))
            print(f"| {rate} | `{plan}` | {r['input_rate']} | {' + '.join(map(str, r['taps']))} | {r['million_mac_per_s']} | "
                  f"{r['cpu_s_per_signal_s']:.4f} | {measure(rate, plan, d, rate * d)['alias']:.1f} |", flush=True)


if __name__ == "__main__":
    if sys.argv[1:] == ["response"]:
        print_response()
    elif sys.argv[1:] == ["cost"]:
        print_cost()
    else:
        unittest.main()
