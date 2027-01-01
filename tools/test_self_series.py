#!/usr/bin/env python3
"""Tests for self_series.py. No radio, no systemd, no root. self_record.py is the real one, in a process of its own; sudo,
systemctl, the tap, the player and the tone shot are stand-ins, and the radio is simulated. A timer is a file armed-NAME.

This file is also the program that the tests start: --series and --child run the real programs with short times."""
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
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import rb_play  # noqa: E402
import rb_tx_load  # noqa: E402
import self_record  # noqa: E402
import self_series  # noqa: E402
from rb_play_selftest import LoadRadio, write_wav  # noqa: E402
from test_rb_tx_load import end_cutoffs_later  # noqa: E402
from test_self_record import SHOT, SUDO  # noqa: E402

SYSTEMCTL = """#!/bin/sh
cd "$STUB_DIR"
case "$*" in
  list-units*) for f in armed-*; do [ -e "$f" ] && echo "${f#armed-}.timer loaded active waiting x"; done; exit 0 ;;
esac
for x; do case "$x" in *.timer) unit=${x%.timer} ;; rb-*) case "$x" in rb-ale*) echo inactive ;; *) echo active ;; esac; exit ;; esac; done
[ -e "armed-$unit" ] && echo active || { echo inactive; exit 3; }
"""
# Writes what rb_play.py writes. The file player.json changes the report; "sleep" in it is the length of the transmission.
PLAYER = """
import hashlib, json, os, signal, sys, time
stub, d = os.environ["STUB_DIR"], sys.argv[sys.argv.index("--log-dir") + 1]
change = json.load(open(stub + "/player.json")) if os.path.exists(stub + "/player.json") else {}
length, code = change.pop("sleep", 0.3), change.pop("exit", 0)
r = dict(sha256=hashlib.sha256(open(sys.argv[-1], "rb").read()).hexdigest(), file_rms=0.1, file_peak=0.1, cutoff="not needed", underruns=0,
         silent_loss_samples=0, sequence_gaps=0, missing_packets=0, result="ok", exit_code=code)
def term(*_):
    open(stub + "/unkeyed", "w").write("SIGTERM")
    print(json.dumps({**r, "exit_code": 1, "result": "interrupted by SIGTERM"}))
    sys.exit(1)
signal.signal(signal.SIGTERM, term)
r.update(change)
open(d + "/rb_play_1.json", "w").write(json.dumps(r))
open(stub + "/calls", "a").write("PLAYER " + os.path.basename(sys.argv[-1]) + "\\n")
time.sleep(length)
print(json.dumps(r))
sys.exit(code)
"""
# Writes what rb_tap.py writes: 1.5 s of noise, then 3 s with the key. tap.json changes its report.
TAP = """
import hashlib, json, os, signal, sys, time
sys.path.insert(0, os.environ["TOOLS"])
from test_self_record import tap_files
stub, out = os.environ["STUB_DIR"], sys.argv[sys.argv.index("--out") + 1]
change = json.load(open(stub + "/tap.json")) if os.path.exists(stub + "/tap.json") else {}
code = change.pop("exit", 0)
tap_files(out, [(1.5, 0.001), (3, float(os.environ.get("KEYED_AMP", 0.2)))], key_at=1.5)
def end(*_):
    json.dump({**dict(result="ok", sequence_gaps=0, missing_packets=0, dropped_in_queue=0, kernel_drops=0,
                      sha256=hashlib.sha256(open(out, "rb").read()).hexdigest()), **change}, open(out + ".json", "w"))
    sys.exit(code)
signal.signal(signal.SIGTERM, end)
print("rb_tap: recording", flush=True)
while True: time.sleep(0.02)
"""


def short_times(real_radio):
    """The programs with short times and stand-ins. Returns a simulated radio where the real one's port would be."""
    d = Path(os.environ["STUB_DIR"])
    assert shutil.which("sudo") == str(d / "sudo")                  # never the real one
    for name, value in dict(TAP=d / "tap.py", PLAYER=d / "player.py", BEFORE_S=0.3, AFTER_S=0.3, TAP_AFTER_S=0.1, MONITOR_S=0.2,
                            FREE_BYTES=0).items():
        setattr(self_record, name, value)
    for name, value in dict(CHILD=[sys.executable, str(Path(__file__).resolve()), "--child"], POLL_S=0.05, RECEIVE_S=0.5,
                            RATE_OK=(20000, 80000), BOOT_ID=d / "boot_id").items():
        setattr(self_series, name, value)
    rb_tx_load.cut_mark = lambda port: str(d / "cut-mark")
    if os.environ.get("NO_ARM"):                                    # for the test without the protection
        bench_run.Timer.arm = lambda timer, seconds: setattr(timer, "end", time.monotonic() + seconds)
        bench_run.Timer.cancel = lambda timer: None
    if not os.environ.get("REAL_SHOT"):
        self_record.TX = d / "shot.py"
    if not real_radio:
        return None
    radio = LoadRadio(amplitude=0.001)
    radio.start()
    self_record.REAL_PORT = radio.port
    return radio


def program(argv):
    which, argv = argv[0], argv[1:]
    radio = short_times("--rehearse" not in argv)
    without_protections()
    try:
        return (self_series if which == "--series" else self_record).main(argv)
    finally:
        if radio:
            radio.quit = True


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        end_cutoffs_later(self, t.name)
        for name, text in (("sudo", SUDO), ("systemctl", SYSTEMCTL), ("tap.py", TAP), ("player.py", PLAYER), ("shot.py", SHOT)):
            (self.d / name).write_text(text)
            (self.d / name).chmod(0o755)
        (self.d / "boot_id").write_text("boot-1\n")
        env = dict(PATH=f"{self.d}:{os.environ['PATH']}", STUB_DIR=str(self.d), HOME=str(self.d), TOOLS=str(HERE),
                   PYTHONPATH=str(HERE), KEYED_AMP="0.2")
        p = mock.patch.dict(os.environ, env)
        p.start()
        self.addCleanup(p.stop)
        self.set, self.out = self.d / "hours", self.d / "out"
        self.set.mkdir()
        for number, mode in ((2, "75L"), (1, "75S")):
            write_wav(str(self.set / f"{mode}.wav"), 2.625 + number / 1000 * 2.625)
            (self.set / f"{mode}.json").write_text(json.dumps(dict(
                schema="hour/1", number=number, mode=mode, file=f"{mode}.wav", length_s=2.625,
                sha256=hashlib.sha256((self.set / f"{mode}.wav").read_bytes()).hexdigest())))
        self.receipts = {}                          # changes of the receipts that the stand-in for the keeper writes
        self.procs = []
        self.addCleanup(self.end_all)

    def end_all(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()

    def arguments(self, *extra, how="--rehearse"):
        return [str(self.set), how, "--dummy-load-confirmed", "--tx-freq", "10000000", "--rx-gain", "0", "--out-dir", str(self.out), *extra]

    def start(self, *extra, how="--rehearse"):
        """The series in the background."""
        log = open(self.d / "series.log", "ab")
        self.addCleanup(log.close)
        p = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--series", *self.arguments(*extra, how=how)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        self.procs.append(p)
        return p

    def end(self, p, code):
        out = p.communicate(timeout=90)[0].decode()
        self.assertEqual(p.returncode, code, out)
        return out

    @contextlib.contextmanager
    def keeper(self):
        """A stand-in for series_keeper.py: a receipt for each hour that has ended."""
        quit = threading.Event()

        def work():
            while not quit.wait(0.02):
                for f in self.out.glob("self-*/tap.bin.json"):
                    path = self.out / "receipt" / f"{f.parent.name}.json"
                    run = self_series.read(f.parent / "run.json") or {}
                    if path.parent.exists() and not path.exists() and "ended" in run:
                        rb_play.write_json(str(path), {"sha256": json.loads(f.read_text())["sha256"], "verdict": "clean", **self.receipts})
        t = threading.Thread(target=work)
        t.start()
        try:
            yield
        finally:
            quit.set()
            t.join()

    REAL = "--expected-dbfs", "-14", "--restarted-ok"           # the stand-in's tone shot is received at 0.2 of full scale

    def go(self, *extra, code=0, keeper=True, how="--rehearse"):
        with self.keeper() if keeper else contextlib.nullcontext():
            return self.end(self.start(*extra, how=how), code)

    def person(self, what, *extra, code=0):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self_series.main([what, str(self.out), *extra]), code, out.getvalue())
        return out.getvalue()

    def until(self, true, seconds=40):
        end = time.monotonic() + seconds
        while not true():
            self.assertLess(time.monotonic(), end, "it did not happen")
            time.sleep(0.02)

    def calls(self, word="PLAYER"):
        f = self.d / "calls"
        return [x for x in f.read_text().splitlines() if word in x] if f.exists() else []

    def sent(self):
        return [x.split()[1].removesuffix(".wav") for x in self.calls()]

    def armed(self):
        return sorted(f.name.rsplit("-", 1)[1] for f in self.d.glob("armed-*"))

    def hours(self):
        return self_series.hours(self.out)

    def kinds(self):
        return [(h.mode, h.kind) for h in self.hours()]

    def stop_text(self):
        return self_series.stop_text(self.out)

    def player(self, **change):
        (self.d / "player.json").write_text(json.dumps(change))

    def doing(self, what):
        return lambda: (self_series.read(self.out / "now.json") or {}).get("doing") == what


class Run(Base):
    def test_two_hours_in_a_row(self):
        """In the order of the modes, each with its own timers, the second only after the first one's receipt."""
        with mock.patch.dict(os.environ, REAL_SHOT="1"):            # here the real rb_tx_load.py, against the simulated radio
            self.go()
        self.assertEqual(self.sent(), ["75S", "75L"])
        self.assertEqual(self.kinds(), [("75S", "counted"), ("75L", "counted")])
        first, second = self.hours()
        self.assertGreater(second.run["started"], first.count["utc"])
        for h in (first, second):
            self.assertFalse(h.tap.exists())
            self.assertTrue((h.folder / "tap.bin.tx").exists() and (h.folder / "tap.bin.json").exists())
        shots = sorted(self.out.glob("self-*-tone-shot"))
        self.assertEqual(len(shots), 1)
        self.assertLess(shots[0].name, first.name)
        self.assertEqual((self.stop_text(), self.armed()), (None, []))
        self.assertIn("All 2 modes are done", self.go())
        self.assertEqual(len(self.sent()), 2)                       # and nothing is keyed when nothing is left
        self.assertEqual(len(sorted(self.out.glob("self-*-tone-shot"))), 1)

    def test_each_hour_has_its_timers_of_the_right_length(self):
        self.go()
        import math
        import re
        found = [re.search(r"--unit=self-\w+-(.+) --on-active=(\d+)", x).groups() for x in self.calls("systemd-run")]
        wanted = [("tone-shot-shot", "60")]
        for mode in ("75S", "75L"):
            source = rb_play.Source(str(self.set / f"{mode}.wav"))
            longest = rb_play.longest_seconds([source])
            source.f.close()
            wanted += [(f"{mode}-check", str(math.ceil(longest * 1.25 + 15))), (f"{mode}-key", str(math.ceil(longest + 30)))]
        self.assertEqual(found, wanted)
        self.assertEqual(len(self.calls("systemctl stop")), 5)
        self.assertEqual(self.armed(), [])

    def test_a_fault_leaves_the_timer_armed_and_ends_the_series(self):
        self.player(cutoff="fired", exit=5)
        out = self.go(code=3)
        self.assertEqual((self.sent(), self.armed()), (["75S"], ["key"]))
        self.assertIn("exit code 3", self.stop_text())
        self.assertEqual(self.kinds(), [("75S", "not counted")])
        self.assertIn("STOPPED", out)
        self.assertIn("is armed", self.go(code=2))                  # the next start refuses while it is armed
        self.assertEqual(self.sent(), ["75S"])

    def test_modes_and_skip_modes(self):
        self.go("--skip-modes", "75S")
        self.assertEqual(self.sent(), ["75L"])
        self.assertIn("not in the set: X", self.go("--skip-modes", "X", code=2))

    def test_sigterm_in_an_hour(self):
        """It is passed on; the player unkeys, self_record.py does its checks and leaves the timer armed."""
        self.player(sleep=30)
        p = self.start()
        self.until(self.sent)
        self.until(lambda: self.armed() == ["key"])
        p.send_signal(signal.SIGTERM)
        out = self.end(p, 1)
        self.assertTrue((self.d / "unkeyed").exists())
        self.assertEqual((self.kinds(), self.armed(), self.stop_text()), ([("75S", "interrupted")], ["key"], None))
        self.assertIn("after", [s["step"] for s in self.hours()[0].run["steps"]])
        self.assertIn("restart the Pi", out)
        self.assertIn("is armed", self.go(code=2))
        for f in self.d.glob("armed-*"):                            # it has acted
            f.unlink()
        self.player()
        self.go()
        self.assertEqual(self.sent(), ["75S", "75S", "75L"])
        self.assertTrue(self.hours()[0].tap.exists())               # an hour that does not count keeps its recording

    def test_sigterm_between_hours(self):
        p = self.start()
        self.until(self.doing("waiting for the receipt"))
        p.send_signal(signal.SIGTERM)
        self.end(p, 1)
        self.assertEqual((self.kinds(), self.armed()), ([("75S", "ended")], []))
        self.go()
        self.assertEqual(self.sent(), ["75S", "75L"])               # the hour was not lost

    def test_the_series_program_is_killed_in_an_hour(self):
        """self_record.py goes on alone: the player ends the hour, the checks are done, and only then is the timer taken away."""
        self.player(sleep=4)
        p = self.start()
        self.until(self.sent)
        self.until(lambda: self.armed() == ["key"])
        p.kill()
        p.wait()
        self.assertEqual(self.armed(), ["key"])
        self.assertIn("still runs", self.go(code=2))                # an orphan is seen
        self.assertIn("STILL DOES", self.person("status"))
        self.until(lambda: self.kinds() == [("75S", "ended")])
        self.until(lambda: not self_series.running())
        run = self.hours()[0].run
        self.assertEqual((run["exit_code"], run["timer"], self.armed(), (self.d / "unkeyed").exists()), (0, "cancelled", [], False))
        self.player()
        self.go()
        self.assertEqual(self.sent(), ["75S", "75L"])               # judged from its files, and not sent again

    def test_everything_is_killed_in_an_hour(self):
        """What the power failure leaves, except that the timer is still there: it stays armed without all of them."""
        self.player(sleep=30)
        p = self.start()
        self.until(lambda: self.sent() and self.armed() == ["key"])
        for f in Path("/proc").glob("[0-9]*"):
            with contextlib.suppress(OSError):
                if f"STUB_DIR={self.d}\0".encode() in (f / "environ").read_bytes() and int(f.name) != os.getpid():
                    os.kill(int(f.name), signal.SIGKILL)
        p.wait()
        self.assertEqual((self.kinds(), self.armed()), ([("75S", "unfinished")], ["key"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self_series.main([x for x in self.arguments(how="--plan") if x != "--dummy-load-confirmed"])
        for text in (self.person("status"), out.getvalue()):
            self.assertRegex(text, "WARNING: self-.*-75S: .*NOT EXAMINED FOR A LOSS")
        self.assertIn("is armed", self.go(code=2))
        for f in self.d.glob("armed-*"):
            f.unlink()
        self.player()
        plan = io.StringIO()
        with contextlib.redirect_stdout(plan):
            self.assertEqual(self_series.main(self.arguments(how="--plan")), 0)
        tap = self.hours()[0].tap
        self.assertIn(f"rm {tap}", plan.getvalue())
        self.go()
        self.assertEqual((self.sent(), tap.exists()), (["75S", "75S", "75L"], True))
        self.assertEqual(len(sorted(self.out.glob("self-*-tone-shot"))), 2)             # the start procedure at each start

    def test_a_second_one_is_refused(self):
        p = self.start()
        self.until(self.doing("waiting for the receipt"))
        self.assertIn("another self_series.py", self.go(code=2, keeper=False))
        self.assertIn("runs: waiting for the receipt", self.person("status"))
        p.send_signal(signal.SIGTERM)
        self.end(p, 1)

    def test_a_folder_holds_one_series(self):
        self.go()
        out = self.go(code=2, *self.REAL, how="--transmit")
        self.assertIn("begun with other options", out)

    def test_a_changed_file_is_not_sent(self):
        with open(self.set / "75S.wav", "r+b") as f:
            f.seek(1000)
            f.write(b"x")
        self.go(code=3)
        self.assertEqual(self.sent(), [])
        self.assertIn("SHA-256 differs", self.stop_text())

    # ---- pause, stop, resume ----

    def test_pause_in_an_hour_and_between_hours(self):
        self.player(sleep=1.5)
        with self.keeper():
            p = self.start()
            self.until(self.sent)
            self.person("pause")
            self.until(self.doing("paused"))
            self.assertEqual(self.kinds(), [("75S", "counted")])    # the hour was finished
            time.sleep(1)
            self.assertEqual((self.sent(), self.armed(), self_series.running()), (["75S"], [], False))
            self.assertIn("PAUSE is there", self.person("status"))
            self.person("resume")
            self.end(p, 0)
        self.assertEqual(self.sent(), ["75S", "75L"])

    def test_pause_before_the_first_hour(self):
        self.out.mkdir()
        (self.out / "PAUSE").touch()
        with self.keeper():
            p = self.start()
            self.until(self.doing("paused"))
            time.sleep(0.5)
            self.assertEqual((self.calls("systemd-run"), list(self.out.glob("self-*"))), ([], []))
            (self.out / "PAUSE").unlink()
            self.end(p, 0)

    def test_stop_in_an_hour(self):
        self.player(sleep=1.5)
        with self.keeper():
            p = self.start()
            self.until(self.sent)
            self.person("stop")
            out = self.end(p, 3)
        self.assertIn("by hand", out)
        self.assertEqual((self.sent(), self.armed(), self.hours()[0].run["exit_code"]), (["75S"], [], 0))
        self.assertIn("by hand", self.go(code=3))                   # it stays until somebody takes it away
        self.assertEqual(self.sent(), ["75S"])
        self.person("resume")
        self.go()
        self.assertEqual(self.sent(), ["75S", "75L"])

    def test_stop_and_pause_directly_before_an_hour(self):
        """They come while the file is checked, after the first look."""
        real = bench_run.check_file
        for name in ("STOP", "PAUSE"):
            with self.subTest(name):
                shutil.rmtree(self.out, ignore_errors=True)
                a = mock.Mock(out_dir=self.out, set=self.set, rehearse=True)
                rows = self_series.hours_run.read_set(self.set)
                self.out.mkdir()
                series, sent = self_series.Series(a, rows, {}), []

                def check(row, path):
                    real(row, path)
                    (self.out / name).touch()

                class Paused(Exception):
                    pass
                with mock.patch.object(bench_run, "check_file", check), mock.patch.object(series, "begin"), \
                        mock.patch.object(series, "send", sent.append), \
                        mock.patch.object(self_series.time, "sleep", mock.Mock(side_effect=Paused)), \
                        contextlib.redirect_stdout(io.StringIO()), \
                        self.assertRaises(self_series.Halt if name == "STOP" else Paused):
                    series.series()
                self.assertEqual(sent, [])

    def test_resume_leaves_the_stop_of_a_fault(self):
        self.out.mkdir()
        self_series.write_stop(self.out, "something broke")
        self.person("stop")
        self.assertIn("something broke", self.person("resume", code=2))
        self.assertIn("something broke", self.stop_text())
        self.person("resume", "--after-fault")
        self.assertIsNone(self.stop_text())

    def test_a_signal_before_the_child_has_begun_is_not_a_fault(self):
        self.out.mkdir()
        series = self_series.Series(mock.Mock(out_dir=self.out, rehearse=True), [], {})
        row = dict(mode="75S", key_s=3, longest_s=5, path="x")
        with contextlib.redirect_stdout(io.StringIO()), mock.patch.object(series, "child", return_value=(-signal.SIGTERM, None)):
            with self.assertRaises(self_series.Fault):              # nobody asked for it
                series.send(row)
            series.signum = signal.SIGTERM
            with self.assertRaises(self_series.Interrupted):
                series.send(row)
        with mock.patch.object(series, "child", return_value=(5, None)), self.assertRaises(self_series.Fault):
            series.tone_shot()                                      # the level did not come back: STOP, also after a signal

    # ---- space ----

    def test_no_room_for_the_next_hour(self):
        with mock.patch.dict(os.environ, NO_ROOM="1"):
            self.go(code=3)
        self.assertEqual(self.sent(), [])
        self.assertIn("GB free, but the next hour needs", self.stop_text())

    def test_the_disk_fills_up_in_an_hour(self):
        """The tap stops at 1 GB, so there is room for STOP."""
        (self.d / "tap.json").write_text(json.dumps({"result": "stopped: less than 1.00 GB free", "exit": 2}))
        self.go(code=3)
        self.assertEqual((self.sent(), self.kinds(), self.armed()), (["75S"], [("75S", "not counted")], []))
        self.assertIn("the tap failed", self.stop_text())

    def test_a_disk_too_full_for_stop_ends_it_too(self):
        self.player(underruns=1)
        with mock.patch.dict(os.environ, NO_STOP="1"):
            out = self.go(code=3)
        self.assertIn("STOP could not be written", out)
        self.assertEqual(self.sent(), ["75S"])

    # ---- receipts ----

    def test_no_receipt(self):
        self.go("--receipt-hours", "0.0003", code=3, keeper=False)
        self.assertEqual((self.sent(), self.kinds()), (["75S"], [("75S", "ended")]))
        self.assertIn("no receipt for", self.stop_text())
        self.assertTrue(self.hours()[0].tap.exists())
        self.person("resume", "--after-fault")
        self.go()                                                   # it came later: the hour counts
        self.assertEqual(self.sent(), ["75S", "75L"])

    def test_a_late_and_a_half_written_receipt(self):
        p = self.start()
        self.until(self.doing("waiting for the receipt"))
        path = self.out / "receipt" / f"{self.hours()[0].name}.json"
        path.write_text('{"verdict": "clean", "sha2')
        time.sleep(1)
        self.assertEqual((self.sent(), self.hours()[0].tap.exists()), (["75S"], True))
        path.unlink()
        with self.keeper():
            self.end(p, 0)
        self.assertEqual(self.sent(), ["75S", "75L"])

    def test_a_receipt_with_another_sha256(self):
        self.receipts = {"sha256": "0" * 64}
        self.go(code=3)
        self.assertIn("another SHA-256", self.stop_text())
        self.assertEqual((self.sent(), self.kinds()), (["75S"], [("75S", "ended")]))
        self.assertTrue(self.hours()[0].tap.exists())

    def test_a_receipt_with_a_loss(self):
        self.receipts = {"verdict": "1 falls of the level"}
        self.go(code=3)
        self.assertIn("1 falls of the level", self.stop_text())
        self.assertEqual((self.sent(), self.kinds()), (["75S"], [("75S", "not counted")]))
        self.assertTrue(self.hours()[0].tap.exists())
        self.receipts = {}
        self.person("resume", "--after-fault")
        self.go()                                                   # a person has looked: the mode is sent again
        self.assertEqual(self.sent(), ["75S", "75S", "75L"])

    # ---- not a rehearsal: stand-ins for everything that reaches the radio ----

    def test_a_restart_of_the_pi(self):
        with mock.patch.dict(os.environ, KEYED_AMP="0.2"):
            level = self.REAL[:2]
            self.assertIn("does not say when", self.go(*level, code=2, how="--transmit"))       # a new folder
            self.go("--modes", "75S", *self.REAL, how="--transmit")
        self.assertEqual(self.sent(), ["75S"])
        (self.d / "boot_id").write_text("boot-2\n")
        self.assertIn("--restarted-ok", self.go(*level, code=2, how="--transmit"))
        self.assertEqual(self.sent(), ["75S"])
        self.go(*self.REAL, how="--transmit")
        self.assertEqual(self.sent(), ["75S", "75L"])
        self.assertEqual(len(sorted(self.out.glob("self-*-tone-shot"))), 2)
        self.go(*level, how="--transmit")                           # the same boot: once is enough

    def test_a_tone_shot_at_the_wrong_level(self):
        """20 dB too strong: the first one of a folder stops too, and another folder does not help."""
        for name in ("out", "new"):
            self.out = self.d / name
            self.go("--expected-dbfs", "-34", "--restarted-ok", code=3, how="--transmit")
            self.assertIn("more than 6 dB from the -34.0 given", self.stop_text())
            self.assertEqual((self.sent(), self.armed()), ([], []))
        self.person("resume", "--after-fault")
        self.assertIn("other options", self.go(*self.REAL, code=2, how="--transmit"))           # another value in the same folder
        self.assertEqual(self.sent(), [])

    def test_a_later_tone_shot_at_the_wrong_level(self):
        self.go("--modes", "75S", *self.REAL, how="--transmit")
        with mock.patch.dict(os.environ, KEYED_AMP="0.05"):         # 12 dB less
            self.go(*self.REAL, code=3, how="--transmit")
        self.assertIn("more than 6 dB from the -14.0 given", self.stop_text())
        self.assertEqual(self.sent(), ["75S"])

    def test_transmit_needs_the_expected_level(self):
        for value in ([], ["--expected-dbfs", "nan"], ["--expected-dbfs", "70.5"]):
            self.assertIn("--transmit needs --expected-dbfs", self.go(*value, code=2, how="--transmit"))
        self.assertFalse(self.out.exists())

    def test_one_series_on_the_radio(self):
        """Also if it works in another folder."""
        p = self.start(*self.REAL, how="--transmit")
        self.until(self.doing("waiting for the receipt"))
        first, self.out = self.out, self.d / "other"
        self.assertIn("another self_series.py --transmit runs", self.go(*self.REAL, code=2, how="--transmit"))
        self.out = first
        p.send_signal(signal.SIGTERM)
        self.end(p, 1)

    def test_the_rest_comes_before_the_tone_shot(self):
        now = time.clock_gettime(time.CLOCK_BOOTTIME)
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        (self.d / ".rb_play_rest.json").write_text(json.dumps({"boot": boot, "until": now + 8, "rest": 8}))
        p = self.start("--modes", "75S", *self.REAL, how="--transmit")
        self.until(lambda: list(self.out.glob("self-*-tone-shot")))
        self.assertGreaterEqual(time.clock_gettime(time.CLOCK_BOOTTIME), now + 8)
        with self.keeper():
            self.assertIn("tone shot: resting", self.end(p, 0))

    def test_the_level_of_an_hour_is_compared_with_the_tone_shot(self):
        self.player(file_rms=0.02)                                  # so 14 dB less are expected than are received
        self.go(*self.REAL, code=3, how="--transmit")
        self.assertIn("level while keyed", self.stop_text())
        self.assertEqual(self.kinds(), [("75S", "not counted")])

    def test_nothing_is_keyed_if_receive_only_does_not_pass(self):
        with mock.patch.dict(os.environ, NARROW="1"):
            self.go(code=3)
        self.assertIn("receive only did not pass", self.stop_text())
        self.assertEqual((self.calls("systemd-run"), self.sent()), ([], []))


class Judge(unittest.TestCase):
    """flaw() on the files of an hour."""

    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.f = Path(t.name) / "self-20261231T000000-600S"
        self.f.mkdir()

    def look(self, reference=-70.55, run={}, player={}, tap={}):
        for name, good, change in (
                ("run.json", dict(file="600S.wav", rehearse=False, exit_code=0, player_exit=0, player_result="ok", timer="cancelled",
                                  level_back=True, tap_exit=0, keyed_check="heard", level_keyed_dbfs=-74.24, ended="x"), run),
                ("rb_play_1.json", dict(cutoff="not needed", underruns=0, silent_loss_samples=0, sequence_gaps=0, missing_packets=0,
                                        sha256="s", file_peak=0.45884, file_rms=0.30258), player),
                ("tap.bin.json", dict(result="ok", sequence_gaps=0, missing_packets=0, dropped_in_queue=0, kernel_drops=0), tap)):
            (self.f / name).write_text(json.dumps({**good, **change}))
        return self_series.flaw(self_series.Hour(self.f), "s", reference)

    def test_the_figures_of_run_4_are_good(self):
        self.assertIsNone(self.look())

    def test_each_flaw(self):
        for where, name, value in (
                ("run", "exit_code", 3), ("run", "player_exit", 6), ("run", "player_result", "1 underrun(s)"), ("run", "timer", "armed"),
                ("run", "timer", "not known"), ("run", "level_back", False), ("run", "tap_exit", 2), ("run", "keyed_check", "NOT HEARD"),
                ("run", "level_keyed_dbfs", -81), ("run", "level_keyed_dbfs", -67), ("run", "level_keyed_dbfs", None),
                ("player", "cutoff", "fired"), ("player", "underruns", 1), ("player", "silent_loss_samples", 63),
                ("player", "sequence_gaps", 1), ("player", "missing_packets", 1), ("player", "sha256", "t"), ("tap", "result", "x"),
                ("tap", "sequence_gaps", 1), ("tap", "missing_packets", 1), ("tap", "dropped_in_queue", 1), ("tap", "kernel_drops", 1),
                ("tap", "kernel_drops", None)):
            with self.subTest(name=name, value=value):
                self.assertTrue(self.look(**{where: {name: value}}))

    def test_a_missing_file_is_a_flaw(self):
        self.look()
        for name in ("rb_play_1.json", "tap.bin.json"):
            os.rename(self.f / name, self.f / "away")
            self.assertIn("missing", self_series.flaw(self_series.Hour(self.f), "s", -70))
            os.rename(self.f / "away", self.f / name)

    def test_clean_hours_in_a_row(self):
        kinds = ["counted", "not counted", "counted", "interrupted", "counted", "unfinished", "ended"]
        self.assertEqual(self_series.streak([mock.Mock(kind=k) for k in kinds]), 2)


class WithoutTheProtection(unittest.TestCase):
    """Take one protection away: the test for it must then fail."""

    def fails(self, name, **env):
        result = unittest.TestResult()
        with mock.patch.dict(os.environ, env):
            Run(name).run(result)
        self.assertTrue(result.failures, f"{name} did not notice that it is gone: {result.errors}")

    def test_stop(self):
        self.fails("test_stop_in_an_hour", WITHOUT="stop")

    def test_receipt(self):
        self.fails("test_no_receipt", WITHOUT="receipt")
        self.fails("test_a_receipt_with_another_sha256", WITHOUT="receipt")
        self.fails("test_a_receipt_with_a_loss", WITHOUT="receipt")

    def test_level(self):
        self.fails("test_a_tone_shot_at_the_wrong_level", WITHOUT="level")

    def test_timer(self):
        self.fails("test_each_hour_has_its_timers_of_the_right_length", NO_ARM="1")
        self.fails("test_everything_is_killed_in_an_hour", NO_ARM="1")

    def test_the_timer_is_taken_away_after_a_fault(self):
        self.fails("test_a_fault_leaves_the_timer_armed_and_ends_the_series", ALWAYS_CANCEL="1")


def without_protections():
    """What the environment asks for, in the programs that the tests start."""
    env = os.environ.get
    if env("NO_ROOM"):
        self_series.shutil = mock.Mock(disk_usage=lambda path: mock.Mock(free=6e8))
    if env("NO_STOP"):
        self_series.write_stop = mock.Mock(side_effect=OSError("No space left on device"))
    if env("NARROW"):
        self_series.RATE_OK = 1, 2
    if env("WITHOUT") == "stop":
        self_series.stop_text = lambda out_dir: None
    if env("WITHOUT") == "receipt":
        self_series.Series.wait_for_receipt = lambda self, hour: {"sha256": None}
    if env("WITHOUT") == "level":
        self_series.shot_flaw = lambda level, expected: None
    if env("ALWAYS_CANCEL"):
        judge = self_record.Trial.judge

        def cancel(trial, *a):
            trial.timer.cancel()
            return judge(trial, *a)
        self_record.Trial.judge = cancel


if __name__ == "__main__":
    if sys.argv[1:2] in (["--series"], ["--child"]):
        sys.exit(program(sys.argv[1:]))
    unittest.main()
