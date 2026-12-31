#!/usr/bin/env python3
"""Tests for self_record.py. No radio, no systemd, no root: sudo, systemctl and the tap are stand-ins. In the good
path the player and rb_rx.py are the real ones against the simulated radio. Each test says whether the cut timer
was taken away or stayed armed."""
import contextlib
import io
import json
import os
import signal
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
import self_record  # noqa: E402
from rb_play_selftest import LoadRadio, write_wav  # noqa: E402
from test_rb_tx_load import end_cutoffs_later  # noqa: E402

# Timers as files, one each. A command that is not systemd's is run, so that the stand-in tap starts.
SUDO = """#!/bin/sh
cd "$STUB_DIR"
echo "sudo $*" >> calls
shift
for x; do case "$x" in --unit=*) unit=${x#--unit=} ;; *.timer) unit=${x%.timer} ;; esac; done
case "$*" in
  systemd-run*) [ -e NO_TIMER ] && exit 1; touch "armed-$unit" ;;
  "systemctl stop"*) rm "armed-$unit" ;;
  journalctl*) echo "kernel: nothing" ;;
  *tap.py*) exec "$@" ;;
esac
"""
SYSTEMCTL = """#!/bin/sh
cd "$STUB_DIR"
for x; do case "$x" in *.timer) unit=${x%.timer} ;; rb-*) cat "state-$x" 2>/dev/null || echo inactive; exit ;; esac; done
[ -e "armed-$unit" ] && echo active || { echo inactive; exit 3; }
"""
TAP = """
import os, signal, sys, time
out = sys.argv[sys.argv.index("--out") + 1]
open(out, "wb").write(b"x")
if os.environ.get("TAP_DIES") == "start":
    sys.exit(2)
def end(*_):
    sys.exit(0)
signal.signal(signal.SIGTERM, end)
print("rb_tap: recording", file=sys.stderr, flush=True)
if os.environ.get("TAP_DIES"):
    time.sleep(0.3)
    sys.exit(2)
while True: time.sleep(0.02)
"""
# A player that writes its log before key-up, as the real one does, and then ends as PLAYER_END says.
PLAYER = """
import json, os, signal, sys, time
d = sys.argv[sys.argv.index("--log-dir") + 1]
open(os.environ["STUB_DIR"] + "/player", "w").write(json.dumps(sys.argv[1:]))
end = os.environ.get("PLAYER_END", "0")
r = dict(exit_code=0, cutoff=os.environ.get("CUTOFF", "not needed"), result="ok")
def term(*_):
    open(os.environ["STUB_DIR"] + "/unkeyed", "w").write("SIGTERM")
    print(json.dumps({**r, "exit_code": 1, "result": "interrupted by SIGTERM"}))
    sys.exit(1)
signal.signal(signal.SIGTERM, term)
open(d + "/rb_play_1.json", "w").write(json.dumps(r))
time.sleep(float(os.environ.get("PLAYER_SLEEP", 0.5)))
if end == "killed":
    os.kill(os.getpid(), signal.SIGKILL)
r.update(exit_code=int(end))
print(json.dumps(r))
sys.exit(int(end))
"""


class Louder(LoadRadio):
    """After it was keyed once it goes on sending a far stronger signal, as a radio that stayed keyed would."""
    was = False

    def look(self, p):
        super().look(p)
        if self.keyed:
            self.was = True

    def packet(self, seq):
        p = super().packet(seq)
        if not self.was:
            return p
        return p[:16] + (b"\x7f" * 3 + b"\x00" * 3 + b"\x00\x00" + b"\x80" + bytes(7)) * 31 + p[16 + 31 * 16:]


class Run(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        end_cutoffs_later(self, t.name)
        for name, text in (("sudo", SUDO), ("systemctl", SYSTEMCTL)):
            (self.d / name).write_text(text)
            (self.d / name).chmod(0o755)
        (self.d / "tap.py").write_text(TAP)
        (self.d / "player.py").write_text(PLAYER)
        self.wav = self.d / "tone.wav"
        write_wav(str(self.wav), 3)
        env = dict(PATH=f"{self.d}:{os.environ['PATH']}", STUB_DIR=str(self.d), HOME=str(self.d))
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(self_record, "TAP", self.d / "tap.py"),
                  mock.patch.object(self_record, "BEFORE_S", 0.6), mock.patch.object(self_record, "AFTER_S", 0.6),
                  mock.patch.object(self_record, "TAP_AFTER_S", 0.2), mock.patch.object(self_record, "MONITOR_S", 0.2),
                  mock.patch.object(self_record, "FREE_BYTES", 0)):
            p.start()
            self.addCleanup(p.stop)
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, s, signal.getsignal(s))

    def stand_in(self, **env):
        for p in (mock.patch.object(self_record, "PLAYER", self.d / "player.py"), mock.patch.dict(os.environ, env)):
            p.start()
            self.addCleanup(p.stop)

    def go(self, *extra, how=("--rehearse",), load=("--dummy-load-confirmed",), radio=None):
        out = io.StringIO()
        patch = mock.patch.object(self_record, "simulated_radio", lambda: bench_run.simulated_radio(radio)) if radio else \
            contextlib.nullcontext()
        with patch, contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = self_record.main([str(self.wav), "--out-dir", str(self.d / "out"), "--tx-freq", "10000000",
                                         *load, *how, *extra])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def folder(self):
        return next((self.d / "out").glob("self-*"))

    def report(self):
        return json.loads((self.folder() / "run.json").read_text())

    def armed(self):
        """The timers that are left, by kind."""
        return sorted(f.name.rsplit("-", 1)[1] for f in self.d.glob("armed-*"))

    def calls(self):
        f = self.d / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def cut_at_once(self):
        return [c for c in self.calls() if c == "sudo -n /usr/bin/true"]

    def test_the_good_path_cancels_the_timer(self):
        code, out = self.go("--rx-gain", "20")
        self.assertEqual(code, 0, out)
        r = self.report()
        self.assertEqual((r["timer"], self.armed(), r["player_exit"], r["cutoff"], r["level_back"], r["tap_exit"]),
                         ("cancelled", [], 0, "not needed", True, 0), r)
        steps = [s["step"] for s in r["steps"]]
        self.assertEqual(steps, ["first", "before", "tap ready", "timer check armed", "player started", "timer key armed",
                                 "player ended", "tap ended", "after", "monitor ended", "kernel log"])
        folder = self.folder()
        for name in ("before.raw", "after.raw", "monitor.jsonl", "player.log", "kernel.log", "tap.log"):
            self.assertTrue((folder / name).stat().st_size, name)
        line = json.loads((folder / "monitor.jsonl").read_text().splitlines()[0])
        self.assertEqual(set(line), {"utc", "cpu_percent", "temp_c", "throttled", "free_mb", "disk_write_ms"})
        log = json.loads(next(folder.glob("rb_play_*.json")).read_text())
        self.assertEqual((log["drive"], log["rx_gain"], log["cutoff_at"] if "cutoff_at" in log else None,
                          log["cut_command"]), (0, 20, None, "true"))
        self.assertEqual(json.loads((folder / "before.raw.json").read_text())["gain_db"], 20)
        self.assertFalse(any("pinctrl" in c for c in self.calls()))
        self.assertEqual(self.cut_at_once(), [])

    def test_the_player_gets_the_fixed_drive_and_level_and_no_load_that_was_not_given(self):
        self.stand_in()
        self.assertEqual(self.go()[0], 0)
        args = json.loads((self.d / "player").read_text())
        for option, value in (("--drive", "0"), ("--peak", "0.1"), ("--duty", "0.9"), ("--cut-command", "true")):
            self.assertEqual(args[args.index(option) + 1], value)
        self.go(load=())
        self.assertNotIn("--dummy-load-confirmed", json.loads((self.d / "player").read_text()))
        for extra in (["--drive", "16"], ["--peak", "1"]):
            self.assertEqual(self.go(*extra)[0], 2)

    def stays_armed(self, code, out, expected=3):
        self.assertEqual(code, expected, out)
        self.assertEqual((self.report()["timer"], self.armed()), ("armed", ["key"]), out)
        self.assertIn("stays armed", out)

    def test_player_killed(self):
        self.stand_in(PLAYER_END="killed")
        self.stays_armed(*self.go())
        self.assertEqual(self.report()["player_exit"], -signal.SIGKILL)

    def test_player_exit_5(self):
        self.stand_in(PLAYER_END="5", CUTOFF="fired")
        self.stays_armed(*self.go())
        self.assertEqual(self.report()["player_exit"], 5)

    def test_player_exit_0_but_the_cutoff_was_needed(self):
        self.stand_in(CUTOFF="fired")
        self.stays_armed(*self.go())

    def test_underruns_cancel_the_timer(self):
        self.stand_in(PLAYER_END="6")
        code, out = self.go()
        self.assertEqual((code, self.report()["timer"], self.armed()), (0, "cancelled", []), out)

    def test_the_tap_dies_and_the_player_goes_on(self):
        self.stand_in(TAP_DIES="1", PLAYER_SLEEP="1.5")
        code, out = self.go()
        self.assertEqual(code, 3, out)
        self.assertIn("THE TAP ENDED", out)
        r = self.report()
        self.assertEqual((r["timer"], self.armed(), r["player_exit"], r["tap_exit"]), ("cancelled", [], 0, 2), r)
        self.assertFalse((self.d / "unkeyed").exists())

    def test_the_tap_does_not_start_and_nothing_is_sent(self):
        self.stand_in(TAP_DIES="start")
        code, out = self.go()
        self.assertEqual((code, self.report()["timer"], self.armed()), (3, "not armed", []), out)
        self.assertFalse((self.d / "player").exists())

    def test_level_not_back_cuts_at_once_and_keeps_the_timer(self):
        code, out = self.go(radio=Louder)
        self.stays_armed(code, out, 5)
        self.assertIn("THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER", out)
        r = self.report()
        self.assertFalse(r["level_back"], r)
        self.assertGreater(r["level_after_dbfs"] - r["level_before_dbfs"], 6)
        self.assertEqual(len(self.cut_at_once()), 1)

    def test_the_runner_gets_sigterm(self):
        self.stand_in(PLAYER_SLEEP="30")

        def signal_it():
            while not (self.d / "player").exists():
                time.sleep(0.05)
            time.sleep(0.5)
            os.kill(os.getpid(), signal.SIGTERM)
        threading.Thread(target=signal_it, daemon=True).start()
        began = time.monotonic()
        code, out = self.go()
        self.stays_armed(code, out, 1)
        self.assertLess(time.monotonic() - began, 15)
        self.assertTrue((self.d / "unkeyed").exists())                    # the player got SIGTERM and ended by itself
        self.assertEqual(self.report()["player_exit"], 1)

    def test_no_timer_no_key(self):
        self.stand_in()
        (self.d / "NO_TIMER").touch()
        code, out = self.go()
        self.assertEqual((code, self.report()["timer"], self.armed()), (3, "not armed", []), out)
        self.assertIn("could not be armed", out)
        self.assertFalse((self.d / "player").exists())

    def test_refused_before_anything(self):
        """The real run's checks, with stand-ins: the player is never reached."""
        self.stand_in()
        good = {"rb-ale-scan": "inactive", "rb-ale-engine": "inactive", "rb-driver": "active", "rb-host": "active"}
        for name, state, says in (("rb-ale-scan", "active", "rb-ale-scan"), ("rb-ale-engine", "activating", "rb-ale-engine"),
                                  ("rb-driver", "inactive", "rb-driver"), ("rb-host", "failed", "rb-host")):
            with self.subTest(name):
                for n, s in {**good, name: state}.items():
                    (self.d / f"state-{n}").write_text(s)
                code, out = self.go(how=())
                self.assertEqual(code, 2, out)
                self.assertIn(says, out)
        for n, s in good.items():
            (self.d / f"state-{n}").write_text(s)
        with mock.patch.object(self_record.rb_tx_load, "cut_mark", lambda port: str(self.wav)):
            code, out = self.go(how=())
        self.assertEqual(code, 2, out)
        self.assertIn("the FPGA was reset", out)
        with mock.patch.object(self_record, "FREE_BYTES", 1e18):
            self.assertIn("GB free", self.go()[1])
        with open(self.d / ".self_record.lock", "a") as f:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
            code, out = self.go()
        self.assertEqual(code, 2, out)
        self.assertIn("another run", out)
        self.assertEqual(self.go(load=(), how=())[0], 2)
        self.assertEqual((self.calls(), (self.d / "player").exists(), list(self.d.glob("out/self-*"))), ([], False, []))


if __name__ == "__main__":
    unittest.main()
