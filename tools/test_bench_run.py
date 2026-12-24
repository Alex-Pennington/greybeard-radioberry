#!/usr/bin/env python3
"""Tests for bench_run.py. No radio, no receiver, no systemd: the player, sudo and systemctl are stand-ins, and in one test
the player is the real one against the simulated radio."""
import contextlib
import hashlib
import io
import json
import os
import signal
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import bench_sim  # noqa: E402
from rb_play_selftest import LoadRadio, write_wav  # noqa: E402

# Timers as files: armed by `sudo -n systemd-run`, taken away by `sudo -n systemctl stop`. FIRED makes them end at once.
STUB = """#!/bin/sh
cd "$STUB_DIR"
echo "$(basename "$0") $*" >> calls
case "$(basename "$0") $*" in
  sudo*systemd-run*) [ -e NO_SUDO ] && exit 1; [ -e FIRED ] || touch armed ;;
  sudo*stop*) rm armed ;;
  systemctl*is-active*) [ -e armed ] && echo active || { echo inactive; exit 3; } ;;
esac
"""
# A player that leaves what it was given, and ends as PLAYER_EXIT says at the mode in PLAYER_AT.
PLAYER = """
import datetime, json, os, sys, time
open(os.environ["STUB_DIR"] + "/player", "a").write(json.dumps(sys.argv[1:]) + "\\n")
open(os.environ["STUB_DIR"] + "/calls", "a").write("PLAYER\\n")
print(json.dumps({"key_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}))
at = os.environ.get("PLAYER_AT", "none") in sys.argv[-1]
time.sleep(float(os.environ.get("PLAYER_SLEEP", 0)) if at else 0)
sys.exit(int(os.environ.get("PLAYER_EXIT", 0)) if at else 0)
"""
RECORDER = """
import os, sys, time
d, n = sys.argv[sys.argv.index("--out-dir") + 1], os.environ["STUB_DIR"]
open(n + "/recorder", "w").write(" ".join(sys.argv[1:]))
open(d + "/rx-1-00000.cs16.part", "wb").write(bytes(100000))
end = time.time() + float(os.environ.get("RECORDER_S", 60))
while time.time() < end: time.sleep(0.02)
sys.exit(2)
"""
# A player that sends 4000 keyed packets, 10 s of signal, as fast as the simulated radio can look at them.
FAST_PLAYER = """
import datetime, json, socket, sys, time
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
port = int(sys.argv[sys.argv.index("--port") + 1])
p = bytearray(1032); p[:4] = b"\\xef\\xfe\\x01\\x02"; p[11] = p[523] = 1
for i in range(4000):
    s.sendto(p, ("127.0.0.1", port))
    if i % 20 == 19: time.sleep(0.005)
print(json.dumps({"key_utc": datetime.datetime.now(datetime.timezone.utc).isoformat()}))
"""


class Bench(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        for name in ("sudo", "systemctl"):
            (self.d / name).write_text(STUB)
            (self.d / name).chmod(0o755)
        (self.d / "player.py").write_text(PLAYER)
        (self.d / "recorder.py").write_text(RECORDER)
        (self.d / "set").mkdir()
        rows = []
        for mode in ("600S", "C3200S", "D3S"):
            path = self.d / "set" / f"{mode}.wav"
            write_wav(str(path), 2.625)                    # 1000 packets
            rows.append(dict(file=path.name, mode=mode, receiver="serial", tool_mode="600S", seed=1, bytes=9, length_s=2.625,
                             sha256=hashlib.sha256(path.read_bytes()).hexdigest(), table_snr_db=5))
        (self.d / "set" / "manifest.json").write_text(json.dumps(dict(signals=rows)))
        env = dict(PATH=f"{self.d}:{os.environ['PATH']}", STUB_DIR=str(self.d), HOME=str(self.d))
        for p in (mock.patch.dict(os.environ, env), mock.patch.object(bench_run, "QUIET_S", 0.1),
                  mock.patch.object(bench_run, "pause", lambda *a: 0.1)):
            p.start()
            self.addCleanup(p.stop)
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            self.addCleanup(signal.signal, s, signal.getsignal(s))

    def stand_ins(self, **env):
        for p in (mock.patch.object(bench_run, "PLAYER", self.d / "player.py"), mock.patch.dict(os.environ, env),
                  mock.patch.object(bench_run, "RECORDER", self.d / "recorder.py")):
            p.start()
            self.addCleanup(p.stop)

    def run_it(self, *extra, how="--transmit", load=("--dummy-load-confirmed",)):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            try:
                code = bench_run.main([str(self.d / "set"), how, *load, "--tx-freq", "10000000", "--out-dir", str(self.d / "out"), *extra])
            except SystemExit as e:
                code = e.code
        return code, out.getvalue()

    def lines(self, name):
        f = self.d / name
        return f.read_text().splitlines() if f.exists() else []

    def sent(self):
        return [json.loads(x) for f in (self.d / "out").glob("*/sent.jsonl") for x in f.read_text().splitlines()]

    def test_the_operator_must_confirm_the_load(self):
        self.stand_ins()
        for how in ("--transmit", "--rehearse"):
            code, out = self.run_it(how=how, load=())
            self.assertEqual(code, 2)
            self.assertIn("--dummy-load-confirmed is required", out)
        self.assertEqual(self.lines("calls"), [])

    def test_no_kind_of_run_is_the_default(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            bench_run.main([str(self.d / "set"), "--dummy-load-confirmed", "--tx-freq", "10000000", "--out-dir", str(self.d)])

    def test_a_timer_for_every_file_taken_away_after_it(self):
        self.stand_ins()
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        kinds = [("arm" if "systemd-run" in c else "cancel" if "stop" in c else c) for c in self.lines("calls") if "is-active" not in c]
        self.assertEqual(kinds, ["arm", "PLAYER", "cancel"] * 3)
        arm = next(c for c in self.lines("calls") if "systemd-run" in c)
        self.assertRegex(arm, r"^sudo -n systemd-run --unit=\S+ --on-active=\d+ --timer-property=AccuracySec=100ms "
                              r"/usr/bin/pinctrl set 27 op dl$")
        self.assertEqual(len(self.sent()), 3)
        self.assertEqual(set(self.sent()[0]), {"start", "length_s", "receiver", "mode", "seed", "bytes"})
        self.assertIn("--source sdrplay", self.lines("recorder")[0])

    def test_it_stops_at_the_first_failure_and_leaves_the_timer(self):
        for code in (1, 5, 6):
            with self.subTest(code=code):
                self.stand_ins(PLAYER_AT="C3200S", PLAYER_EXIT=str(code))
                got, out = self.run_it()
                self.assertEqual(got, 3)
                self.assertTrue((self.d / "armed").exists())
                self.assertIn("--from C3200S", out)
                self.assertIn("timer stays armed", out)
                self.assertEqual([len(self.lines("player")), len(self.sent())], [2, 1])
                for f in ("armed", "calls", "player"):
                    (self.d / f).unlink()
                for f in (self.d / "out").glob("*/sent.jsonl"):
                    f.unlink()

    def test_it_goes_on_at_a_mode(self):
        self.stand_ins()
        self.assertEqual(self.run_it("--from", "C3200S")[0], 0)
        self.assertEqual([json.loads(x)[-1].split("/")[-1] for x in self.lines("player")], ["C3200S.wav", "D3S.wav"])
        self.assertEqual(self.run_it("--from", "D99X")[0], 2)

    def test_a_recorder_that_ends_stops_the_player(self):
        self.stand_ins(RECORDER_S="1.5", PLAYER_AT="600S", PLAYER_SLEEP="30")
        began = time.monotonic()
        code, out = self.run_it()
        self.assertEqual(code, 3)
        self.assertLess(time.monotonic() - began, 10)
        self.assertIn("the recorder ended with exit code 2", out)
        self.assertTrue((self.d / "armed").exists())

    def test_no_timer_no_transmission(self):
        self.stand_ins()
        (self.d / "NO_SUDO").touch()
        self.assertEqual(self.run_it()[0], 3)
        self.assertEqual(self.lines("player"), [])

    def test_a_timer_that_fired_stops_the_run(self):
        self.stand_ins(PLAYER_AT="600S", PLAYER_SLEEP="1")
        threading.Timer(1.0, lambda: (self.d / "armed").unlink()).start()
        code, out = self.run_it()
        self.assertEqual(code, 3)
        self.assertIn("the cut timer had fired", out)
        self.assertEqual(len(self.lines("player")), 1)

    def test_a_changed_file_is_refused(self):
        self.stand_ins()
        with open(self.d / "set" / "D3S.wav", "ab") as f:
            f.write(b"x")
        self.assertEqual(self.run_it()[0], 2)
        self.assertEqual(self.lines("calls"), [])

    def test_a_file_that_the_player_would_damage_is_refused(self):
        self.stand_ins()
        path, manifest = self.d / "set" / "D3S.wav", self.d / "set" / "manifest.json"
        write_wav(str(path), 1.5)
        m = json.loads(manifest.read_text())
        m["signals"][2]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        manifest.write_text(json.dumps(m))
        code, out = self.run_it()
        self.assertEqual(code, 2)
        self.assertIn("whole number of packets", out)

    def test_a_rehearsal_cannot_reach_the_radio(self):
        self.stand_ins()
        code, out = self.run_it(how="--rehearse")
        self.assertEqual(code, 0, out)
        for x in map(json.loads, self.lines("player")):
            self.assertNotEqual(int(x[x.index("--port") + 1]), 1024)
            self.assertEqual(x[x.index("--cut-command") + 1], "true")
        self.assertNotIn("pinctrl", (self.d / "calls").read_text())
        self.assertIn("/usr/bin/true", (self.d / "calls").read_text())
        self.assertIn("--source stdin", self.lines("recorder")[0])

    def test_a_rehearsal_with_the_real_receiver_keeps_no_signal(self):
        self.stand_ins()
        (self.d / "player.py").write_text(FAST_PLAYER)
        looked, at_end = [0], {}
        look, stop = LoadRadio.look, bench_run.Run.stop_recorder

        def counted(radio, p):
            looked[0] += radio.keyed
            look(radio, p)

        def stopped(run):
            at_end.update(held=tracemalloc.get_traced_memory()[0], stdin=os.readlink(f"/proc/{run.recorder.pid}/fd/0"))
            stop(run)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        before = tracemalloc.get_traced_memory()[0]
        with mock.patch.object(LoadRadio, "look", counted), mock.patch.object(bench_run.Run, "stop_recorder", stopped):
            code, out = self.run_it("--real-receiver", how="--rehearse")
        self.assertEqual(code, 0, out)
        self.assertGreater(looked[0], 6000)                         # each would hold 2 kB: 12 MB
        held = (at_end["held"] - before) / 1e6
        print(f"held after {looked[0]} keyed packets: {held:.1f} MB", file=sys.stderr)
        self.assertLess(held, 3)
        self.assertEqual(at_end["stdin"], "/dev/null")
        self.assertIn("--source sdrplay", self.lines("recorder")[0])

    def test_a_rehearsal_records_the_bursts_where_the_schedule_says(self):
        with mock.patch.object(bench_run, "QUIET_S", 3), mock.patch.object(bench_run, "pause", lambda *a: 3):
            code, out = self.run_it("--modes", "600S,D3S", how="--rehearse")
        self.assertEqual(code, 0, out)
        folder = next((self.d / "out").iterdir())
        first = next(folder.glob("rx-*-00000.wav"))
        recording = bench_sim.Recording(Path(str(first)[:-len("-00000.wav")]))
        for s in self.sent():
            at = round((bench_sim.seconds(s["start"]) - recording.began) * 48000)
            inside, before = recording.read(at + 24000, at + 48000), recording.read(at - 48000, at - 24000)
            self.assertGreater(float((inside ** 2).mean()), 100 * float((before ** 2).mean()))


if __name__ == "__main__":
    unittest.main()
