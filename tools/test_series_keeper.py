#!/usr/bin/env python3
"""Tests for series_keeper.py with folders in place of the two computers. The recordings are calculated: a WAV file goes through
the player's own filter, is mirrored and weakened, gets noise, and is written as rb_tap.py writes it. The store's side runs as
its own process, as over ssh. The decoder's bundle is a stand-in; hours_decode.py is the real one."""
import contextlib
import hashlib
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rb_play  # noqa: E402
import rb_tap  # noqa: E402
import series_keeper as sk  # noqa: E402

RATE = 48000
KEYED_DBFS, NOISE_DBFS = -74.2, -106.2                  # as in run 4
# list-units: the timers that the test names. FAIL: systemd does not answer.
SYSTEMCTL = """#!/bin/sh
[ -e "$STUB_DIR/timers" ] && cat "$STUB_DIR/timers"
[ ! -e "$STUB_DIR/no-systemd" ]
"""
# The real tar; what the file "break" says is done once to what it sends: cut (the connection breaks), or bad (one byte differs).
TAR = """#!/usr/bin/env python3
import os, subprocess, sys
stub = os.environ["STUB_DIR"]
plan = open(stub + "/break").read().split() if os.path.exists(stub + "/break") else []
if "-cf" not in sys.argv or not plan:
    os.execv("REAL", ["tar", *sys.argv[1:]])
open(stub + "/break", "w").write(" ".join(plan[1:]))
data = subprocess.run(["REAL", *sys.argv[1:]], stdout=subprocess.PIPE).stdout
at = data.rindex(b"\\xef\\xfe\\x01\\x06") + 100
sys.stdout.buffer.write(data[:at] if plan[0] == "cut" else data[:at] + bytes([data[at] ^ 1]) + data[at + 1:])
sys.stdout.flush()
sys.exit(255 if plan[0] == "cut" else 0)
"""
# What hours_decode.py takes from the bundle. The file "decoder" in the bundle says how it ends.
RUNNER_LIB = """
class RunError(Exception): pass
class Tools:
    def __init__(self, path): pass
def count_errors_stream(sent, got):
    wrong = 0 if sent[0] == got else 8 * len(sent[0])
    return dict(delivered_bits=8 * len(got), bit_errors=wrong, missing_bits=wrong, extra_bits=0, slip_hint=None)
"""
STREAM_RX = """
import os, signal, wave
from pathlib import Path
def receive_stream(mode, tools, audio, work, more):
    says = (Path(__file__).parent / "decoder").read_text()
    if says == "killed": os.kill(os.getpid(), signal.SIGKILL)
    if says == "no message": raise KeyError("mode_decoded")
    w = wave.open(str(audio)); assert w.getnframes() > 48000
    return b"data" if says == "exact" else b"", dict(mode_decoded="600S", messages=1, eom=True), None
"""


def write(path, x):
    with wave.open(str(path), "wb") as w:
        w.setparams((1, 2, RATE, 0, "NONE", ""))
        w.writeframes(np.rint(x * 32767).astype("<i2").tobytes())


def on_the_air(wav, before_s=0.6, after_s=0.1, seed=1):
    """The I/Q that the radio would send for this file, as (n, 2) integers of 24 bits, from the start of the session."""
    source = rb_play.Source(str(wav))
    z = np.concatenate(list(source.blocks()))
    source.f.close()
    z *= 10 ** (KEYED_DBFS / 20) / np.sqrt(np.mean(np.abs(z) ** 2))
    z = np.concatenate([np.zeros(int(before_s * RATE)), z, np.zeros(int(after_s * RATE))])
    z = z[:len(z) // 126 * 126]
    rng = np.random.default_rng(seed)
    z = z + 10 ** (NOISE_DBFS / 20) * (rng.normal(size=len(z)) + 1j * rng.normal(size=len(z))) / np.sqrt(2)
    return np.rint(np.stack([z.real, -z.imag], 1) * 2**23).astype(np.int64)          # the radio mirrors


def make_hour(pi, name, wav, change=lambda iq: iq, wait_ms=0, lose=0, before_s=0.6):
    """pi/NAME as self_record.py leaves it. change: what happens to the I/Q. wait_ms: one packet comes this much late.
    lose: this many packets are missing."""
    folder = pi / name
    folder.mkdir(parents=True)
    iq = change(on_the_air(wav, before_s))
    n = len(iq) // 126
    iq = iq[:n * 126]
    b = np.zeros((n * 126, 8), np.uint8)
    for col in (0, 1):
        v = iq[:, col] & 0xFFFFFF
        for k in range(3):
            b[:, 3 * col + k] = v >> (16 - 8 * k) & 0xFF
    b = b.reshape(n, 1008)
    p = np.zeros(n, np.dtype([("ns", "<u8"), ("head", "u1", 4), ("seq", ">u4"), ("rest", "u1", rb_tap.SIZE - 8)]))
    p["ns"] = 1_800_000_000 * 10**9 + (np.arange(n) * 126 * 1e9 / RATE).astype(np.uint64)
    p["ns"][n // 2:n // 2 + 1] += np.uint64(wait_ms * 1e6)
    p["ns"] = np.maximum.accumulate(p["ns"])
    p["head"], p["seq"] = (0xEF, 0xFE, 1, 6), np.arange(n)
    p["rest"][:, 8:512], p["rest"][:, 520:] = b[:, :504], b[:, 504:]
    if lose:
        p = np.delete(p, slice(n // 2, n // 2 + lose))
    p.tofile(folder / "tap.bin")
    (folder / "tap.bin.tx").write_bytes(b"".join(rb_tap.RECORD_TX.pack(int(t), i, rb_tap.DATA, 1) for i, t in enumerate(p["ns"])))
    sha = hashlib.sha256((folder / "tap.bin").read_bytes()).hexdigest()
    (folder / "tap.bin.json").write_text(json.dumps(dict(sha256=sha, dropped_in_queue=0, kernel_drops=0)))
    source = rb_play.Source(str(wav))
    source.scan(rb_play.Stop())
    source.f.close()
    (folder / "rb_play_1.json").write_text(json.dumps(source.report))
    (folder / "run.json").write_text(json.dumps(dict(file=wav.name, exit_code=0, ended="x", level_keyed_dbfs=KEYED_DBFS)))
    return sha


def modem_like(seconds, seed=2):
    """A PSK-like signal: 1800 Hz, 2400 symbols of 8 phases per second."""
    rng = np.random.default_rng(seed)
    n = int(seconds * 2400)
    n -= n * 20 % 126 // 20
    symbols = np.repeat(np.exp(2j * np.pi * rng.integers(0, 8, n) / 8), 20)
    return 0.4 * (symbols * np.exp(2j * np.pi * 1800 / RATE * np.arange(len(symbols)))).real


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        self.pi, self.store, self.set, self.bundle = (self.d / x for x in ("pi", "store", "set", "bundle"))
        self.pi.mkdir()
        self.set.mkdir()
        self.bundle.mkdir()
        (self.bundle / "runner_lib.py").write_text(RUNNER_LIB)
        (self.bundle / "stream_rx.py").write_text(STREAM_RX)
        self.decoder("exact")
        real = shutil.which("tar")
        for name, text in (("systemctl", SYSTEMCTL), ("tar", TAR.replace("REAL", real))):
            (self.d / name).write_text(text)
            (self.d / name).chmod(0o755)
        p = mock.patch.dict(os.environ, PATH=f"{self.d}:{os.environ['PATH']}", STUB_DIR=str(self.d), HOME=str(self.d))
        p.start()
        self.addCleanup(p.stop)
        self.wav = self.set / "600S.wav"
        write(self.wav, modem_like(2.5))
        (self.set / "600S.bin").write_bytes(b"data")
        (self.set / "600S.json").write_text(json.dumps(dict(mode="600S", data_s=2, bytes=4, receiver="serial", payload="600S.bin",
                                                            tool_mode="600S")))
        self.name = "self-20261231T000000-600S"

    def decoder(self, says):
        (self.bundle / "decoder").write_text(says)

    def keeper(self, *extra, bundle=True):
        """One turn, as the program does it: (exit code, what it said)."""
        out, old = io.StringIO(), signal.getsignal(signal.SIGTERM)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = sk.main(["--pi-dir", str(self.pi), "--store-dir", str(self.store), "--once",
                            *(["--bundle", str(self.bundle), "--set", str(self.set)] if bundle else []), *extra])
        signal.signal(signal.SIGTERM, old)
        return code, out.getvalue()

    def object(self):
        return sk.Keeper(mock.Mock(pi=None, store=None, pi_dir=str(self.pi), store_dir=str(self.store), store_tools=str(HERE),
                                   bundle=str(self.bundle), set=str(self.set), store_free_gb=0, copy_hours=1))

    def read(self, *path):
        return sk.load(self.d.joinpath(*path))

    def receipt(self, name=None):
        return self.read("pi", "receipt", f"{name or self.name}.json")

    def stop_text(self):
        f = self.pi / "STOP"
        return f.read_text() if f.exists() else None

    def all_done(self, sha):
        """The end of a clean hour, whatever happened on the way."""
        folder = self.store / self.name
        self.assertEqual((self.receipt()["verdict"], self.receipt()["sha256"]), ("clean", sha))
        self.assertTrue(self.read("pi", "decoded", f"{self.name}.json")["exact"])
        self.assertFalse((folder / "tap.bin").exists() or (folder / "converted").exists())
        packed = subprocess.run(["zstd", "-dcq", str(folder / "tap.bin.zst")], stdout=subprocess.PIPE, check=True).stdout
        self.assertEqual(hashlib.sha256(packed).hexdigest(), sha)
        self.assertTrue((folder / "tap.bin.tx").exists() and (folder / "decoded" / "got.bin").parent.exists())
        self.assertEqual((list(self.store.glob("*.partial")), self.stop_text()), ([], None))
        self.assertTrue((self.pi / self.name / "tap.bin").exists())                 # nothing is deleted on the Pi


class Keep(Base):
    def test_a_clean_hour(self):
        sha = make_hour(self.pi, self.name, self.wav)
        code, out = self.keeper()
        self.assertEqual(code, 0, out)
        self.all_done(sha)
        status = self.read("store", "keeper-status.json")
        self.assertEqual((status["clean"], status["decoded_exactly"], status["error"]), (1, 1, None))
        figures = self.receipt()["figures"]
        self.assertAlmostEqual(figures["on_air_s"], figures["file_s"], delta=0.03)
        before = (self.store / self.name / "verdict.json").stat().st_mtime_ns
        self.assertEqual(self.keeper()[0], 0)                                       # nothing is done twice
        self.assertEqual((self.store / self.name / "verdict.json").stat().st_mtime_ns, before)

    def test_ended_at_any_step_and_started_again(self):
        """The program dies before its command number n, for every n. The next start must bring the hour to the same end."""
        real, n = sk.Place.command, 0

        class Killed(BaseException):
            pass
        while True:
            n += 1
            shutil.rmtree(self.pi)
            shutil.rmtree(self.store, ignore_errors=True)
            sha = make_hour(self.pi, self.name, self.wav)
            left = [n]

            def command(place, argv):
                left[0] -= 1
                if not left[0]:
                    raise Killed
                return real(place, argv)
            try:
                with mock.patch.object(sk.Place, "command", command):
                    self.keeper()
                break                                                               # it needs fewer than n commands
            except Killed:
                pass
            with self.subTest(killed_before_command=n):
                code, out = self.keeper()
                self.assertEqual(code, 0, out)
                self.all_done(sha)
        self.assertGreater(n, 10)

    def test_the_connection_breaks_in_the_copy(self):
        sha = make_hour(self.pi, self.name, self.wav)
        (self.d / "break").write_text("cut")
        code, out = self.keeper()
        self.assertEqual((code, self.receipt()), (1, None), out)
        self.assertIn("broke off", self.read("store", "keeper-status.json")["error"])
        self.assertEqual([f.name for f in self.store.glob("self-*")], [f"{self.name}.partial"])
        self.assertEqual(self.keeper()[0], 0)
        self.all_done(sha)

    def test_a_damaged_copy(self):
        sha = make_hour(self.pi, self.name, self.wav)
        (self.d / "break").write_text("bad")
        code, out = self.keeper()
        self.assertEqual((code, self.receipt()), (1, None), out)
        self.assertIn("another SHA-256", out)
        self.assertEqual(self.keeper()[0], 0)
        self.all_done(sha)

    def test_a_file_that_is_damaged_on_the_pi(self):
        make_hour(self.pi, self.name, self.wav)
        with open(self.pi / self.name / "tap.bin", "r+b") as f:
            f.seek(5000)
            f.write(b"xyz")
        keeper = sk.Keeper(mock.Mock(pi=None, store=None, pi_dir=str(self.pi), store_dir=str(self.store), store_tools=str(HERE),
                                     bundle=None, set=str(self.set), store_free_gb=0, copy_hours=1))
        for _ in range(3):
            self.assertIsNone(self.receipt())
            with self.assertRaises(sk.Trouble), contextlib.redirect_stdout(io.StringIO()):
                keeper.turn()
        self.assertIn("3 times", self.receipt()["verdict"])

    def test_the_store_is_full(self):
        make_hour(self.pi, self.name, self.wav)
        code, out = self.keeper("--store-free-gb", "1e9")
        self.assertEqual((code, self.receipt(), list(self.store.glob("self-*"))), (1, None, []), out)
        self.assertIn("GB free on the store", self.read("store", "keeper-status.json")["error"])

    def test_it_waits_while_the_radio_may_be_keyed(self):
        make_hour(self.pi, self.name, self.wav)
        (self.d / "timers").write_text("self-1-600S-key.timer loaded active waiting x\n")
        self.assertIn("self-1-600S-key.timer is armed", self.keeper()[1])
        (self.d / "timers").unlink()
        (self.d / "no-systemd").touch()
        self.assertIn("the timers are not known", self.keeper()[1])
        (self.d / "no-systemd").unlink()
        (self.d / "rb_play.py").write_text("import time; time.sleep(60)")
        p = subprocess.Popen([sys.executable, str(self.d / "rb_play.py")])
        try:
            self.assertIn("rb_play.py runs", self.keeper()[1])
        finally:
            p.kill()
            p.wait()
        self.assertEqual((self.receipt(), list(self.store.glob("self-*"))), (None, []))

    def test_it_stays_away_until_the_hour_is_over(self):
        import time
        (self.pi / "now.json").write_text(json.dumps({"doing": "sending", "until": time.time() + 1000}))
        keeper = sk.Keeper(mock.Mock(pi=None, store=None, pi_dir=str(self.pi), store_dir=str(self.store), store_tools=str(HERE), bundle=None))
        keeper.turn()
        with mock.patch.object(keeper, "on_pi", side_effect=AssertionError("it logged in")):
            keeper.turn()

    def test_only_hours_that_can_count(self):
        make_hour(self.pi, "self-1-600S", self.wav)
        make_hour(self.pi, "self-2-600S", self.wav)
        make_hour(self.pi, "self-3-600S", self.wav)
        (self.pi / "self-1-600S" / "run.json").write_text('{"file": "600S.wav"}')                     # not ended
        (self.pi / "self-2-600S" / "run.json").write_text('{"file": "600S.wav", "ended": "x", "exit_code": 3}')
        (self.pi / "not-counted").mkdir()
        (self.pi / "not-counted" / "self-3-600S.json").write_text('{"why": "x"}')
        self.assertEqual(self.keeper()[0], 0)
        self.assertEqual((list(self.store.glob("self-*")), (self.pi / "receipt").exists()), ([], False))

    def test_a_receipt_that_is_cut_short_is_not_written(self):
        place = sk.Place("the Pi", None)
        with self.assertRaises(sk.Trouble):
            place.ask(["python3", "-c", sk.ON_PI, "put", str(self.pi), "receipt/x.json", "100"], b'{"verdict"')
        self.assertEqual(list(self.pi.iterdir()), [])

    # ---- the decoder ----

    def test_not_exact_stops_the_series(self):
        make_hour(self.pi, self.name, self.wav)
        (self.pi / "STOP").write_text("by hand\n")
        self.decoder("wrong")
        self.assertEqual(self.keeper()[0], 0)
        self.assertEqual(self.receipt()["verdict"], "clean")
        self.assertIn("by hand\n", self.stop_text())
        self.assertIn(f"{self.name} was not decoded exactly: NOT EXACT", self.stop_text())
        self.assertFalse(self.read("pi", "decoded", f"{self.name}.json")["exact"])
        (self.pi / "STOP").unlink()
        self.keeper()
        self.assertIsNone(self.stop_text())                                         # said once

    def test_no_message_is_not_exact(self):
        make_hour(self.pi, self.name, self.wav)
        self.decoder("no message")
        self.keeper()
        self.assertIn("no message was found", self.stop_text())
        self.assertFalse(self.read("pi", "decoded", f"{self.name}.json")["exact"])

    def test_a_decoder_that_is_killed_says_nothing_about_the_hour(self):
        sha = make_hour(self.pi, self.name, self.wav)
        self.decoder("killed")
        self.assertEqual(self.keeper()[0], 1)
        self.assertIn("could not be decoded", self.stop_text())
        self.assertIsNone(self.read("pi", "decoded", f"{self.name}.json"))
        (self.pi / "STOP").unlink()
        self.decoder("exact")
        self.assertEqual(self.keeper()[0], 0)                                       # the next start tries again
        self.all_done(sha)

    def test_a_connection_lost_in_the_decode_is_no_result_of_it(self):
        sha = make_hour(self.pi, self.name, self.wav)
        real = sk.Keeper.on_store

        def lost(keeper, op, *args, **kw):
            if op == "decode":
                raise sk.Trouble("the store: Connection closed (exit code 255)")
            return real(keeper, op, *args, **kw)
        with mock.patch.object(sk.Keeper, "on_store", lost):
            self.assertEqual(self.keeper()[0], 1)
        self.assertIsNone(self.stop_text())
        self.assertEqual(self.keeper()[0], 0)
        self.all_done(sha)

    def test_one_hour_that_fails_does_not_block_the_others(self):
        """The second is decoded all the same, the third gets no receipt, and the Pi is left alone while it sends."""
        import time
        names = [f"self-20261231T00000{i}-600S" for i in range(3)]
        for name in names[:2]:
            make_hour(self.pi, name, self.wav)
        keeper, real = self.object(), sk.Keeper.on_store

        def no_pack(keeper, op, *args, **kw):
            if op == "pack" and names[0] in args[0]:
                raise sk.Trouble("the store: x")
            return real(keeper, op, *args, **kw)
        with mock.patch.object(sk.Keeper, "on_store", no_pack), contextlib.redirect_stdout(io.StringIO()):
            (self.pi / "now.json").write_text(json.dumps({"doing": "sending", "until": time.time() + 1000}))
            with self.assertRaisesRegex(sk.Trouble, "the store: x"):
                keeper.turn()
            self.assertGreater(keeper.quiet_until, time.monotonic() + 900)
            self.assertTrue(self.read("pi", "decoded", f"{names[1]}.json")["exact"])
            with mock.patch.object(keeper, "on_pi", side_effect=AssertionError("it logged in")):
                keeper.turn()
            (self.pi / "now.json").unlink()
            keeper.quiet_until = 0
            make_hour(self.pi, names[2], self.wav)
            with self.assertRaisesRegex(sk.Trouble, f"no receipt for it: {names[0]} could not be packed or decoded: the store: x"):
                keeper.turn()
        self.assertIsNone(self.receipt(names[2]))
        with contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(sk.Trouble):
                keeper.turn()                                                       # packs and decodes the first one now
            keeper.turn()
        self.assertEqual((self.receipt(names[2])["verdict"], keeper.failed, self.stop_text()), ("clean", {}, None))

    def test_a_failure_is_known_after_a_restart(self):
        """The decoder gave no result. The keeper is started again and the next hour comes: no receipt until the first is decoded."""
        make_hour(self.pi, self.name, self.wav)
        self.decoder("killed")
        self.assertEqual(self.keeper()[0], 1)
        second = "self-20261231T000009-600S"
        make_hour(self.pi, second, self.wav)
        self.assertEqual(self.keeper()[0], 1)
        self.assertIsNone(self.receipt(second))
        self.assertIn("could not be packed or decoded", self.read("store", "keeper-status.json")["error"])
        self.decoder("exact")
        self.keeper()
        self.assertEqual(self.keeper()[0], 0)
        self.assertEqual(self.receipt(second)["verdict"], "clean")

    def test_a_stop_that_was_not_sent_comes_before_the_next_receipt(self):
        make_hour(self.pi, self.name, self.wav)
        self.decoder("wrong")
        keeper, real, sent, broken = self.object(), sk.Keeper.on_pi, [], [True]
        second = "self-20261231T000009-600S"

        def on_pi(keeper, op, *args, **kw):
            if op == "stop" and broken[0]:
                raise sk.Trouble("the Pi: no connection")
            sent.extend([op, *args] if op != "look" else [])
            return real(keeper, op, *args, **kw)
        with mock.patch.object(sk.Keeper, "on_pi", on_pi), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(sk.Trouble, "no connection"):
                keeper.turn()
            make_hour(self.pi, second, self.wav)
            sent.clear()
            with self.assertRaisesRegex(sk.Trouble, "no connection"):
                keeper.turn()
            self.assertEqual((sent, self.receipt(second)), ([], None))              # nothing at all without STOP
            broken[0] = False
            keeper.turn()
        self.assertLess(sent.index("stop"), sent.index(f"receipt/{second}.json"))
        self.assertIn("was not decoded exactly", self.stop_text())

    def test_an_hour_that_is_given_up(self):
        """As in the manual: its folder is moved away on the store, and then the next hour gets its receipt."""
        make_hour(self.pi, self.name, self.wav)
        self.decoder("killed")
        self.keeper()
        (self.store / "given-up").mkdir()
        os.rename(self.store / self.name, self.store / "given-up" / self.name)
        (self.pi / "decoded").mkdir()
        (self.pi / "decoded" / f"{self.name}.json").write_text('{"exact": false, "line": "given up"}')
        second = "self-20261231T000009-600S"
        make_hour(self.pi, second, self.wav)
        self.decoder("exact")
        self.assertEqual(self.keeper()[0], 0)
        self.assertEqual(self.receipt(second)["verdict"], "clean")
        self.assertFalse((self.store / self.name).exists())                         # not copied again
        import self_series
        self.assertEqual(self_series.Hour(self.pi / self.name).kind, "not counted")

    def test_too_many_hours_wait_for_their_decode(self):
        keeper = self.object()
        hour = dict(verdict={"verdict": "clean"}, packed=True, decode=None, failed=None)
        hours = {n: dict(hour) for n in "abcd"}
        self.assertIn("3 hours wait", keeper.behind("d", hours))
        hours["a"]["decode"] = {"exact": True}
        self.assertIsNone(keeper.behind("d", hours))
        keeper.a.bundle = None                                                      # nothing is decoded, so nothing waits
        hours["a"]["decode"] = None
        self.assertIsNone(keeper.behind("d", hours))

    def test_a_decode_cut_off_while_it_unpacks(self):
        """Half a tap.bin and half of the converted files are left."""
        sha = make_hour(self.pi, self.name, self.wav)
        self.assertEqual(self.keeper(bundle=False)[0], 0)
        folder = self.store / self.name
        (folder / "tap.bin").write_bytes(b"half")
        (folder / "converted.part").mkdir()
        self.assertEqual(self.keeper()[0], 0)
        self.all_done(sha)

    def test_a_decoder_that_comes_later(self):
        sha = make_hour(self.pi, self.name, self.wav)
        self.assertEqual(self.keeper(bundle=False)[0], 0)
        self.assertEqual((self.receipt()["verdict"], (self.store / self.name / "converted").exists()), ("clean", False))
        self.assertEqual(self.keeper()[0], 0)
        self.all_done(sha)


class Losses(Base):
    """What the store says about recordings with one fault each."""

    def verdict(self, wav=None, signals=True, **kw):
        shutil.rmtree(self.pi)
        sha = make_hour(self.pi, self.name, wav or self.wav, **kw)
        folder = self.pi / self.name
        (folder / "copied.json").write_text(json.dumps({"sha256": sha}))
        v = sk.at_store_judge(folder, self.set if signals else None)
        return v["verdict"], v["figures"]

    @staticmethod
    def mute(at_s, ms, gain=0.0):
        def change(iq):
            a = int(at_s * RATE)
            iq[a:a + ms * 48] = np.rint(iq[a:a + ms * 48] * gain) + np.random.default_rng(5).integers(-20, 20, (ms * 48, 2))
            return iq
        return change

    def test_a_fall_of_the_level(self):
        for ms in (2, 39, 66):
            with self.subTest(ms=ms):
                verdict, figures = self.verdict(change=self.mute(2, ms))
                self.assertIn("falls of the level by more than 20 dB, the first at 2.0", verdict)
                self.assertGreater(figures["dips"], figures["dips_of_the_signal"])

    def test_the_signals_own_dip(self):
        """A dip that the sent file has too is no loss, and a loss in the same hour is still found."""
        x = modem_like(2.5)
        x[48000:48000 + 40 * 48] *= 0.03
        wav = self.set / "D12L.wav"
        write(wav, x)
        verdict, figures = self.verdict(wav)
        self.assertEqual(verdict, "clean")
        self.assertGreater(figures["dips_of_the_signal"], 0)
        self.assertIn("no --set", self.verdict(wav, signals=False)[0])
        verdict, figures = self.verdict(wav, change=self.mute(1.9, 20))
        self.assertIn("1 falls of the level by more than 20 dB, the first at 1.9", verdict)

    def test_noise_that_would_hide_a_loss(self):
        def noise(dbfs):
            def change(iq):
                return iq + np.rint(np.random.default_rng(9).normal(size=iq.shape) * 10 ** (dbfs / 20) * 2**23 / np.sqrt(2)).astype(np.int64)
            return change
        self.assertEqual(self.verdict(change=noise(-102))[0], "clean")
        verdict, figures = self.verdict(change=noise(-96))
        self.assertIn("a loss could not be seen", verdict)
        self.assertAlmostEqual(figures["noise_dbfs"], -95.9, delta=1)
        self.assertIn("no noise before the signal", self.verdict(before_s=0.05)[0])

    def test_a_late_packet(self):
        self.assertEqual(self.verdict(wait_ms=8)[0], "clean")
        self.assertIn("waits of more than 12 ms", self.verdict(wait_ms=15)[0])

    def test_missing_packets(self):
        verdict, _ = self.verdict(lose=1)
        self.assertIn("1 packets missing", verdict)
        self.assertIn("1 gaps", verdict)

    def test_clipped_samples(self):
        def change(iq):
            iq[60000] = 2**23 - 1
            return iq
        self.assertIn("clipped samples: 1 in the I/Q", self.verdict(change=change)[0])

    def test_an_end_that_is_missing(self):
        self.assertIn("s on the air for a file of", self.verdict(change=lambda iq: iq[:-RATE])[0])

    def test_a_full_store_is_no_verdict(self):
        with mock.patch.object(rb_tap, "convert", return_value=({"result": "stopped: less than 1.00 GB free"}, 5)), \
                self.assertRaises(RuntimeError):
            self.verdict()
        self.assertFalse((self.pi / self.name / "verdict.json").exists())

    def test_a_file_that_cannot_be_judged(self):
        self.assertIn("could not be judged", self.verdict(change=lambda iq: iq[:126])[0])


if __name__ == "__main__":
    unittest.main()
