#!/usr/bin/env python3
"""Tests for self_record.py. No radio, no systemd, no root: sudo, systemctl and the tap are stand-ins. In the good
path the player and rb_rx.py are the real ones against the simulated radio. Each test says whether the cut timer
was taken away or stayed armed."""
import contextlib
import io
import json
import os
import shutil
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
case "$*" in list-units*) cat timers 2>/dev/null; exit 0 ;; esac
for x; do case "$x" in *.timer) unit=${x%.timer} ;; rb-*) cat "state-$x" 2>/dev/null || echo inactive; exit ;; esac; done
[ -e "armed-$unit" ] && echo active || { echo inactive; exit 3; }
"""
TAP = """
import os, signal, sys, time
out = sys.argv[sys.argv.index("--out") + 1]
open(out, "wb").write(b"x")
if os.environ.get("KEYED_AMP"):
    sys.path.insert(0, os.environ["TOOLS"])
    import rb_tap
    from test_self_record import tap_files
    tap_files(out, [(1.5, 0.001), (3, float(os.environ["KEYED_AMP"]))], key_at=1.5)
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
if os.environ.get("CUT_OK"):
    r["cut_command_succeeded"] = os.environ["CUT_OK"] == "yes"
for _ in range(int(os.environ.get("CHATTER", 0))):
    print("x" * 200, file=sys.stderr, flush=True)
if os.environ.get("WARN"):
    print(f"rb cutoff: WARNING: {os.environ['WARN']}: NO: not allowed. A busy computer", file=sys.stderr, flush=True)
def term(*_):
    open(os.environ["STUB_DIR"] + "/unkeyed", "w").write("SIGTERM")
    print(json.dumps({**r, "exit_code": 1, "result": "interrupted by SIGTERM"}))
    sys.exit(1)
signal.signal(signal.SIGTERM, term)
open(d + "/rb_play_1.json", "w").write(json.dumps(r))
time.sleep(float(os.environ.get("PLAYER_SLEEP", 0.5)))
if end == "killed":
    os.kill(os.getpid(), signal.SIGKILL)
if end == "noreport":
    sys.exit(2)
r.update(exit_code=int(end))
print(json.dumps(r))
sys.exit(int(end))
"""


# The stand-in for rb_tx_load.py: shot.iq with its marks, the key from 0.5 to 3.5 s.
SHOT = """
import json, os, sys
import numpy as np
args = sys.argv[1:]
open(os.environ["STUB_DIR"] + "/shot", "w").write(json.dumps(args))
end = os.environ.get("SHOT_END", "0")
if end != "0":
    sys.exit(int(end))
out = args[args.index("--out") + 1]
x = np.full((4 * 48000, 2), int(0.001 * 2**23), "<i4")
x[24000:168000] = int(float(os.environ.get("KEYED_AMP", 0.2)) * 2**23)
x.tofile(out)
meta = {"key_start_sample": 24000, "key_end_sample": 168000}
json.dump(meta, open(out + ".json", "w"))
print(json.dumps(meta))
"""


def tap_files(path, parts, key_at=None):
    """A recording as rb_tap.py writes it: parts of (seconds, amplitude), and the player's key from key_at to the end."""
    import numpy as np
    import rb_tap
    dt = 126 / 48000
    ns, t0, t = [], 1_700_000_000 * 10**9, 0.0
    with open(path, "wb") as f, open(path + ".tx", "wb") as tx:
        for seconds, amp in parts:
            v = int(amp * 2**23).to_bytes(3, "big")
            payload = bytes(16) + (v + v + bytes(2)) * 63 + bytes(8) + (v + v + bytes(2)) * 63
            for _ in range(int(seconds / dt)):
                now = t0 + int(t * 1e9)
                f.write(now.to_bytes(8, "little") + payload[:1032].ljust(1032, b"\0"))
                keyed = key_at is not None and t >= key_at
                tx.write(rb_tap.RECORD_TX.pack(now, 0, rb_tap.DATA, int(keyed)))
                t += dt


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
        (self.d / "shot.py").write_text(SHOT)
        self.wav = self.d / "tone.wav"
        write_wav(str(self.wav), 3)
        env = dict(PATH=f"{self.d}:{os.environ['PATH']}", STUB_DIR=str(self.d), HOME=str(self.d), TOOLS=str(HERE),
                   PYTHONPATH=str(HERE))
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(self_record, "TAP", self.d / "tap.py"),
                  mock.patch.object(self_record, "BEFORE_S", 0.6), mock.patch.object(self_record, "AFTER_S", 0.6),
                  mock.patch.object(self_record, "TAP_AFTER_S", 0.2), mock.patch.object(self_record, "MONITOR_S", 0.2),
                  mock.patch.object(self_record, "FREE_BYTES", 0),
                  mock.patch.object(self_record, "tell", lambda _, line: print(line, file=sys.stderr))):
            p.start()
            self.addCleanup(p.stop)
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, s, signal.getsignal(s))

    def stand_in(self, **env):
        for p in (mock.patch.object(self_record, "PLAYER", self.d / "player.py"), mock.patch.dict(os.environ, env)):
            p.start()
            self.addCleanup(p.stop)

    def station(self, **env):
        """A run that is not a rehearsal, on stand-ins: a simulated radio where the real one's port would be, the
        station's units as they must be, and sudo, player, tap and tone shot that are not the real ones."""
        self.assertEqual(shutil.which("sudo"), str(self.d / "sudo"))        # never the real one
        radio = LoadRadio(amplitude=0.001)
        radio.start()
        self.addCleanup(radio.join)
        self.addCleanup(setattr, radio, "quit", True)
        for n, state in (("rb-ale-scan", "inactive"), ("rb-ale-engine", "inactive"), ("rb-driver", "active"),
                         ("rb-host", "active")):
            (self.d / f"state-{n}").write_text(state)
        self.stand_in(**{"KEYED_AMP": "0.2", **env})
        for p in (mock.patch.object(self_record, "REAL_PORT", radio.port),
                  mock.patch.object(self_record, "TX", self.d / "shot.py"),
                  mock.patch.object(self_record.rb_tx_load, "cut_mark", lambda port: str(self.d / "cut-mark"))):
            p.start()
            self.addCleanup(p.stop)

    def real(self, *extra):
        return self.go("--rx-gain", "0", *extra, how=())

    def shot(self, *extra, how=("--rehearse",)):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = self_record.main(["--tone-shot", "--out-dir", str(self.d / "out"), "--tx-freq", "10000000",
                                         "--dummy-load-confirmed", *how, *extra])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def real_cuts(self):
        return [c for c in self.calls() if c.startswith("sudo -n /usr/bin/pinctrl")]

    def step_names(self):
        return [s["step"] for s in self.report()["steps"]]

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
        code, out = self.go()
        self.stays_armed(code, out)
        self.assertEqual(self.report()["player_exit"], -signal.SIGKILL)
        self.assertEqual(len(self.cut_at_once()), 1)
        steps = self.step_names()
        self.assertLess(steps.index("cut at once"), steps.index("tap ended"))

    def test_a_cutoff_that_holds_the_players_output_does_not_hold_up_the_cut(self):
        """The real cutoff process has the player's stdout, and goes on for as long as its cuts fail."""
        player = PLAYER.replace("import json, os, signal, sys, time", "import json, os, signal, subprocess, sys, time\n"
                                "subprocess.Popen(['sleep', '20'])", 1)
        self.assertNotEqual(player, PLAYER)
        (self.d / "player.py").write_text(player)
        for how, cuts in (("killed", 1), ("5", 1), ("0", 0)):
            with self.subTest(how=how):
                shutil.rmtree(self.d / "out", ignore_errors=True)
                for f in [*self.d.glob("armed-*"), self.d / "calls"]:
                    f.unlink(missing_ok=True)
                self.stand_in(PLAYER_END=how, CUTOFF="not needed" if how == "0" else "FAILED")
                began = time.monotonic()
                self.go()
                self.assertLess(time.monotonic() - began, 15)
                self.assertEqual(len(self.cut_at_once()), cuts)

    def test_a_hung_disk_does_not_hold_up_the_cut(self):
        self.stand_in(PLAYER_END="killed")
        seen, real = [], self_record.Trial.step

        def step(trial, name, *a, **k):          # what writes run.json, after the player's end
            if name == "player ended":
                seen.append(len(self.cut_at_once()))
            return real(trial, name, *a, **k)
        with mock.patch.object(self_record.Trial, "step", step):
            self.go()
        self.assertEqual(seen, [1])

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
        self.assertEqual(self.report()["player_exit"], 6)
        self.assertIn("exit code 6", self.report()["result"])
        self.assertIn("exit code 6", out.splitlines()[-1])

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
                code, out = self.go("--rx-gain", "0", how=())
                self.assertEqual(code, 2, out)
                self.assertIn(says, out)
        for n, s in good.items():
            (self.d / f"state-{n}").write_text(s)
        (self.d / "timers").write_text("hours-1-key.timer loaded active waiting x\n")
        code, out = self.go("--rx-gain", "0", how=())
        self.assertEqual(code, 2, out)
        self.assertIn("hours-1-key.timer", out)
        (self.d / "timers").unlink()
        with mock.patch.object(self_record.rb_tx_load, "cut_mark", lambda port: str(self.wav)):
            code, out = self.go("--rx-gain", "0", how=())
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
        code, out = self.go(how=())
        self.assertEqual(code, 2, out)
        self.assertIn("--rx-gain is required", out)
        self.assertEqual((self.calls(), (self.d / "player").exists(), list(self.d.glob("out/self-*"))), ([], False, []))

    def test_no_report_and_no_confirmed_cutoff_cut_at_once(self):
        for env, cuts in ((dict(PLAYER_END="noreport"), 1), (dict(CUTOFF="not armed"), 1), (dict(CUTOFF="fired"), 1),
                          (dict(CUTOFF="fired", CUT_OK="no"), 1), (dict(CUTOFF="fired", CUT_OK="yes"), 0)):
            with self.subTest(env=env):
                shutil.rmtree(self.d / "out", ignore_errors=True)
                for f in [*self.d.glob("armed-*"), self.d / "calls"]:
                    f.unlink(missing_ok=True)
                with mock.patch.dict(os.environ, env):
                    self.stand_in()
                    code, out = self.go()
                self.stays_armed(code, out)
                self.assertEqual(len(self.cut_at_once()), cuts, out)

    def test_the_cut_comes_before_any_word_about_it(self):
        seen = []
        self.stand_in(PLAYER_END="killed")
        with mock.patch.object(self_record, "say", lambda text: seen.append((text, len(self.cut_at_once())))):
            self.go()
        self.assertEqual([n for t, n in seen if "CUT AT ONCE" in t], [1])
        self.assertFalse([t for t, n in seen if "CUT" in t.upper() and n == 0 and "timer" not in t.lower()], seen)

    @contextlib.contextmanager
    def on_fd(self, fd):
        """The real tell(), and fd as this program's standard output and error."""
        saved = os.dup(1), os.dup(2)
        with mock.patch.object(self_record, "tell", self_record.rb_tx_load.tell), open(fd, "w", closefd=False) as f, \
                contextlib.redirect_stdout(f), contextlib.redirect_stderr(f):
            try:
                os.dup2(fd, 1)
                os.dup2(fd, 2)
                yield
            finally:
                os.dup2(saved[0], 1)
                os.dup2(saved[1], 2)
                for x in saved:
                    os.close(x)
                with contextlib.suppress(OSError):
                    f.flush()

    def run_quietly(self, fd):
        with self.on_fd(fd):
            return self_record.main([str(self.wav), "--out-dir", str(self.d / "out"), "--tx-freq", "10000000",
                                     "--dummy-load-confirmed", "--rehearse"])

    def test_a_full_disk_for_the_output_stops_nothing(self):
        self.stand_in(PLAYER_END="killed")
        fd = os.open("/dev/full", os.O_WRONLY)
        self.addCleanup(os.close, fd)
        try:
            code = self.run_quietly(fd)
        except OSError:                          # closing a buffered file on /dev/full
            code = None
        self.assertEqual((code, self.report()["timer"], self.armed(), len(self.cut_at_once())), (3, "armed", ["key"], 1))
        self.assertIn("after", self.step_names())

    def test_a_terminal_that_takes_nothing_holds_up_nothing(self):
        self.stand_in(CHATTER="400")
        read, write = os.pipe()
        os.set_blocking(write, False)
        with contextlib.suppress(BlockingIOError):
            while True:
                os.write(write, b"x" * 4096)
        os.set_blocking(write, True)
        def drain():                             # frees whoever waits for the pipe
            while os.read(read, 65536):
                pass
        rescue = threading.Timer(45, drain)      # a run that writes to the terminal itself would hang for good
        rescue.daemon = True
        rescue.start()
        began = time.monotonic()
        code = self.run_quietly(write)
        ran = time.monotonic() - began           # signals need the main thread, so the run is in it
        rescue.cancel()
        threading.Thread(target=drain, daemon=True).start()
        self.assertLess(ran, 40)
        self.assertEqual((code, self.report()["timer"], self.armed()), (0, "cancelled", []))

    def test_an_oserror_after_the_player_is_a_fault_and_not_a_refusal(self):
        self.stand_in()
        with mock.patch.object(self_record.Trial, "kernel_log", side_effect=OSError("disk gone")):
            code, out = self.go()
        self.assertEqual(code, 3, out)
        self.assertNotIn("REFUSED", out)
        self.assertIn("disk gone", out)

    def test_a_timer_that_may_be_gone_is_not_known(self):
        self.stand_in()
        real = bench_run.Timer.cancel

        def cancel(timer):
            if timer.unit.endswith("-key"):
                raise bench_run.Fault("the cut timer could not be taken away")
            real(timer)
        with mock.patch.object(bench_run.Timer, "cancel", cancel):
            code, out = self.go()
        self.assertEqual((code, self.report()["timer"]), (3, "not known"), out)
        self.assertIn("not known whether", out)

    def test_a_player_without_real_time_is_stopped(self):
        for name in ("real_time_priority", "memory_locked"):
            with self.subTest(name):
                shutil.rmtree(self.d / "out", ignore_errors=True)
                for f in [*self.d.glob("armed-*"), self.d / "unkeyed", self.d / "cut-mark"]:
                    f.unlink(missing_ok=True)
                self.station(WARN=name, PLAYER_SLEEP="30")
                began = time.monotonic()
                code, out = self.real()
                self.assertEqual((code, self.report()["timer"], bool(self.armed())), (3, "armed", True), out)
                self.assertLess(time.monotonic() - began, 20)
                self.assertTrue((self.d / "unkeyed").exists())
                self.assertIn(name, self.report()["result"])
                self.assertIn(f"player: rb cutoff: WARNING: {name}", out)

    def test_the_warning_is_only_shown_in_a_rehearsal(self):
        self.stand_in(WARN="memory_locked")
        code, out = self.go()
        self.assertEqual(code, 0, out)
        self.assertIn("player: rb cutoff: WARNING: memory_locked", out)

    def test_a_real_run_that_was_heard(self):
        self.station()
        code, out = self.real()
        r = self.report()
        self.assertEqual((code, r["timer"], self.armed(), r["keyed_check"]), (0, "cancelled", [], "heard"), out)
        self.assertIn("no carrier heard after the end", r["result"])
        self.assertGreater(r["level_keyed_dbfs"] - r["level_before_dbfs"], 20)
        self.assertEqual(self.real_cuts(), [])

    def test_a_real_run_that_was_not_heard_keeps_the_timer(self):
        for env in (dict(KEYED_AMP="0.003"), dict(KEYED_AMP="0.2", TAP_DIES="1", PLAYER_SLEEP="1")):
            with self.subTest(env=env):
                shutil.rmtree(self.d / "out", ignore_errors=True)
                for f in self.d.glob("armed-*"):
                    f.unlink()
                if env.get("TAP_DIES"):
                    env["KEYED_AMP"] = ""
                self.station(**env)
                code, out = self.real()
                self.assertEqual((code, self.report()["timer"], self.armed()), (3, "armed", ["key"]), out)
                self.assertIn("did not hear the transmission", out)
                self.assertIn("proves nothing", out)
                self.assertEqual(self.real_cuts(), [])

    def test_a_rehearsal_skips_the_level_while_keyed_and_says_so(self):
        self.assertEqual(self.go()[0], 0)
        r = self.report()
        self.assertIsNone(r["level_keyed_dbfs"])
        self.assertIn("skipped", r["keyed_check"])

    def test_the_level_while_keyed_is_of_a_few_seconds_after_key_up(self):
        trial = self_record.Trial(mock.Mock(tone_shot=False, file=self.wav, rehearse=False, rx_gain=0))
        trial.folder = self.d
        tap_files(str(self.d / "tap.bin"), [(1.5, 0.001), (0.4, 0.5), (2.4, 0.1), (3, 0.9)], key_at=1.5)
        self.assertAlmostEqual(trial.keyed_level(), 20 * __import__("math").log10(0.1 * 2**0.5), delta=0.1)

    def test_tone_shot_rehearsal_with_the_real_tone_program(self):
        code, out = self.shot()
        self.assertEqual(code, 0, out)
        r = self.report()
        self.assertEqual((r["timer"], self.armed(), r["player_exit"]), ("cancelled", [], 0), r)
        folder = self.folder()
        self.assertTrue((folder / "shot.iq").stat().st_size, out)
        meta = json.loads((folder / "shot.iq.json").read_text())
        self.assertEqual((meta["drive"], meta["amp"], meta["tones"], meta["key_s"], meta["tx_freq"], meta["freq_hz"]),
                         (0, 0.1, [1233.0], 5.0, 10000000, 10000000))
        self.assertEqual(self.step_names(), ["first", "before", "timer shot armed", "player started", "player ended",
                                             "after", "monitor ended", "kernel log"])
        self.assertFalse((folder / "tap.bin").exists())
        arm = next(c for c in self.calls() if "systemd-run" in c)
        self.assertIn("--on-active=60", arm)
        self.assertIn(f"--unit={folder.name}-shot", arm)

    def test_tone_shot_real(self):
        self.station()
        code, out = self.shot("--rx-gain", "0", how=())
        self.assertEqual((code, self.report()["timer"], self.report()["keyed_check"]), (0, "cancelled", "heard"), out)
        self.assertEqual(self.real_cuts(), [])
        self.assertNotIn("--cut-command", (self.d / "shot").read_text())

    def test_tone_shot_faults(self):
        for env, cuts in ((dict(SHOT_END="5"), 1), (dict(SHOT_END="2"), 1), (dict(KEYED_AMP="0.003"), 0)):
            with self.subTest(env=env):
                shutil.rmtree(self.d / "out", ignore_errors=True)
                for f in [*self.d.glob("armed-*"), self.d / "calls", self.d / "cut-mark"]:
                    f.unlink(missing_ok=True)
                self.station(**{"SHOT_END": "0", **env})
                code, out = self.shot("--rx-gain", "0", how=())
                self.assertEqual((code, self.report()["timer"], self.armed()), (3, "armed", ["shot"]), out)
                self.assertEqual(len(self.real_cuts()), cuts, out)

    def test_tone_shot_without_a_timer_does_not_key(self):
        self.station()
        (self.d / "NO_TIMER").touch()
        code, out = self.shot("--rx-gain", "0", how=())
        self.assertEqual(code, 3, out)
        self.assertFalse((self.d / "shot").exists())
        self.assertEqual(self.real_cuts(), [])

    def test_tone_shot_takes_no_file_and_a_real_one_needs_a_gain(self):
        self.assertEqual(self.go("--tone-shot")[0], 2)
        self.assertIn("--rx-gain is required", self.shot(how=())[1])


if __name__ == "__main__":
    unittest.main()
