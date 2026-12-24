#!/usr/bin/env python3
"""Tests for hours_run.py, with the stand-ins of test_bench_run.py: no radio, no receiver, no systemd."""
import contextlib
import datetime
import hashlib
import io
import json
import os
import re
import signal
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import hours_run  # noqa: E402
import test_bench_run  # noqa: E402
from rb_play_selftest import write_wav  # noqa: E402

# As in test_bench_run.py, but each timer has its own file.
STUB = """#!/bin/sh
cd "$STUB_DIR"
echo "$(basename "$0") $*" >> calls
for x; do case "$x" in --unit=*) unit=${x#--unit=} ;; *.timer) unit=${x%.timer} ;; esac; done
case "$(basename "$0") $*" in
  sudo*systemd-run*) touch "armed-$unit" ;;
  sudo*stop*) rm "armed-$unit" ;;
  systemctl*is-active*) [ -e "armed-$unit" ] && echo active || { echo inactive; exit 3; } ;;
esac
"""
# Ends as the next word of the file "ends" says, 0 without one. Leaves a log before key-up, as the player does.
PLAYER = """
import datetime, json, os, sys, time
d = os.environ["STUB_DIR"]
open(d + "/calls", "a").write("PLAYER " + sys.argv[-1].split("/")[-1] + "\\n")
ends = open(d + "/ends").read().split() if os.path.exists(d + "/ends") else []
end = int(ends[0]) if ends else 0
open(d + "/ends", "w").write(" ".join(ends[1:]))
now = datetime.datetime.now(datetime.timezone.utc)
r = dict(key_utc=now.isoformat(), unkey_utc=now.isoformat(), exit_code=end, underruns=int(end == 6), cutoff=os.environ.get("CUTOFF", "not needed"))
open(sys.argv[sys.argv.index("--log-dir") + 1] + "/rb_play_1.json", "w").write(json.dumps(r))
time.sleep(float(os.environ.get("PLAYER_SLEEP", 0.3)))
print(json.dumps(r))
sys.exit(end)
"""
# Records until SIGTERM. The file "gap" gives the time of a gap, seconds from now, for one recording.
RECORDER = """
import datetime, json, os, signal, sys, time
d, stub = sys.argv[sys.argv.index("--out-dir") + 1], os.environ["STUB_DIR"]
open(d + "/rx-1-00000.cs16.part", "wb").write(bytes(100000))
if os.path.exists(stub + "/gap"):
    at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=float(open(stub + "/gap").read()))
    os.unlink(stub + "/gap")
    print("rx_record: GAP at sample 5, " + at.isoformat() + ": 480, injected", flush=True)
def end(*_):
    open(d + "/rx-1-run.json", "w").write("{}")
    sys.exit(0)
signal.signal(signal.SIGTERM, end)
while True: time.sleep(0.02)
"""


class Hours(unittest.TestCase):
    lines = test_bench_run.Bench.lines

    def setUp(self):
        test_bench_run.Bench.setUp(self)
        for name, text in (("player.py", PLAYER), ("recorder.py", RECORDER), ("sudo", STUB), ("systemctl", STUB)):
            (self.d / name).write_text(text)
        for p in (mock.patch.object(bench_run, "PLAYER", self.d / "player.py"), mock.patch.object(bench_run, "RECORDER", self.d / "recorder.py"),
                  mock.patch.object(hours_run, "POLL_S", 0.02), mock.patch.object(hours_run, "SPARE_BYTES", 0)):
            p.start()
            self.addCleanup(p.stop)
        self.set, self.state, self.out = self.d / "hours", self.d / "state", self.d / "out"
        self.set.mkdir()
        (self.state / "sent").mkdir(parents=True)
        (self.state / "refused").mkdir()
        for number, mode in ((2, "75L"), (1, "75S"), (3, "D1U")):
            write_wav(str(self.set / f"{mode}.wav"), 2.625)
            (self.set / f"{mode}.bin").write_bytes(mode.encode())
            (self.set / f"{mode}.json").write_text(json.dumps(dict(
                schema="hour/1", number=number, mode=mode, file=f"{mode}.wav", payload=f"{mode}.bin", receiver="serial", tool_mode="75S",
                length_s=2.625, bytes=3, sha256=hashlib.sha256((self.set / f"{mode}.wav").read_bytes()).hexdigest())))

    def go(self, *extra, how="--transmit", feed=True):
        """Runs it. With feed, a stand-in for the transfer reports each closed recording."""
        out, quit = io.StringIO(), threading.Event()

        def transfer():
            while not quit.wait(0.02):
                for f in self.out.glob("hours-*/rx-1-run.json"):
                    (self.state / "sent" / f.parent.name).touch()
        t = threading.Thread(target=transfer)
        if feed:
            t.start()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
                try:
                    code = hours_run.main([str(self.set), how, "--dummy-load-confirmed", "--tx-freq", "10000000", "--out-dir", str(self.out),
                                           "--transfer-state", str(self.state), *extra])
                except SystemExit as e:
                    code = e.code
        finally:
            quit.set()
            if feed:
                t.join()
        return code, out.getvalue()

    def armed(self):
        return [f.name.split("-")[-1] for f in self.d.glob("armed-*")]

    def played(self):
        return [x.split()[1].removesuffix(".wav") for x in self.lines("calls") if x.startswith("PLAYER")]

    def test_each_mode_once_in_order_and_nothing_twice(self):
        code, out = self.go()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.played(), ["75S", "75L", "D1U"])
        folders = sorted(self.out.glob("hours-*"))
        self.assertEqual([f.name.split("-")[-1] for f in folders], ["75S", "75L", "D1U"])
        for f, mode in zip(folders, self.played()):
            self.assertRegex(f.name, r"^hours-\d{8}T\d{6}_\d{6}-\w+$")
            self.assertEqual((f / f"{mode}.bin").read_text(), mode)
            self.assertEqual(json.loads((f / "hour.json").read_text())["mode"], mode)
            self.assertEqual(json.loads((f / "sent.jsonl").read_text())["length_s"], 2.625)
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.played()), 3)

    def test_there_is_always_a_timer_and_a_short_one_while_keyed(self):
        self.go("--modes", "75S")
        calls = [c for c in self.lines("calls") if "is-active" not in c]
        kinds = [c.split()[0] if c.startswith("PLAYER") else ("arm " if "systemd-run" in c else "stop ") +
                 re.search(r"-(check|key)\b", c)[1] for c in calls]
        self.assertEqual(kinds, ["arm check", "PLAYER", "arm key", "stop check", "stop key"])
        seconds = [int(re.search(r"--on-active=(\d+)", c)[1]) for c in calls if "systemd-run" in c]
        self.assertLess(seconds[1], 2.625 + 5 + bench_run.START_S)
        self.assertGreater(seconds[0], seconds[1])
        self.assertTrue(all("pinctrl set 27 op dl" in c for c in calls if "systemd-run" in c))

    def test_an_hour_with_underruns_is_sent_again(self):
        (self.d / "ends").write_text("6 6 0")
        code, out = self.go("--modes", "75S")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.played(), ["75S"] * 3)
        self.assertEqual(len(list(self.out.glob("*/sent.jsonl"))), 1)
        self.assertEqual([json.loads(f.read_text())["why"] for f in self.out.glob("*/not-counted.jsonl")], ["1 underrun(s) in the player"] * 2)
        self.assertEqual(self.armed(), [])

    def test_it_stops_after_three_times(self):
        (self.d / "ends").write_text("6 6 6 0")
        code, out = self.go()
        self.assertEqual((code, self.played()), (3, ["75S"] * 3), out)
        self.assertIn("sent 3 times", out)

    def test_underruns_with_a_cutoff_that_acted_stop_it(self):
        (self.d / "ends").write_text("6")
        with mock.patch.dict(os.environ, CUTOFF="fired"):
            self.assertEqual(self.go()[0], 3)
        self.assertEqual(self.played(), ["75S"])
        self.assertEqual(self.armed(), ["key"])

    def test_every_other_fault_stops_it_with_the_timer_armed_and_it_goes_on(self):
        for end in (1, 2, 3, 4, 5):
            with self.subTest(end):
                (self.d / "ends").write_text(f"{'0 ' if end == 1 else ''}{end}")
                code, out = self.go()
                self.assertEqual(code, 3, out)
                self.assertEqual(self.armed(), ["key"])
                next(self.d.glob("armed-*")).unlink()
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(self.played(), ["75S"] + ["75L"] * 6 + ["D1U"])

    def test_a_gap_inside_does_not_count_and_one_outside_does(self):
        for seconds, times in (("0.2", 2), ("3600", 1), ("-3600", 1)):
            with self.subTest(seconds):
                (self.d / "gap").write_text(seconds)
                self.out = self.d / f"out{seconds}"
                (self.d / "calls").unlink(missing_ok=True)
                code, out = self.go("--modes", "75S")
                self.assertEqual((code, len(self.played())), (0, times), out)
                self.assertIn("GAP at sample 5", out)

    def test_how_near_a_gap_may_be(self):
        began = datetime.datetime(2026, 12, 24, 12, tzinfo=datetime.timezone.utc)
        for at, size, inside in ((3601.6, "32", False), (-0.9, "31", False), (-0.9, "38400", True), (-0.1, "32", True), (3601.1, "32", True),
                                 (0, "32", True), (1800, "32", True), (1800, "unknown length", True), (3601.6, "unknown length", False)):
            with self.subTest(at=at, size=size):
                time_ = (began + datetime.timedelta(seconds=at)).isoformat(timespec="microseconds")
                (self.d / "recorder.log").write_text(f"rx_record: GAP at sample 5, {time_}: {size}, lost\n")
                self.assertEqual(bool(hours_run.gap_inside(self.d, dict(start=began.isoformat(), length_s=3601.0))), inside)
        (self.d / "recorder.log").write_text("rx_record: GAP at sample 5: 32, lost\n")         # no time: it may be anywhere
        self.assertTrue(hours_run.gap_inside(self.d, dict(start=began.isoformat(), length_s=3601.0)))

    def test_a_recording_that_was_not_closed_does_not_count(self):
        self.go("--modes", "75S")
        next(self.out.glob("*/rx-1-run.json")).unlink()
        self.go("--modes", "75S")
        self.assertEqual(self.played(), ["75S"] * 2)

    def test_it_waits_for_the_store(self):
        code, out = self.go("--transfer-hours", "0.0001", feed=False)
        self.assertEqual((code, self.played()), (3, ["75S"]), out)
        self.assertIn("not in the store after", out)
        self.assertEqual(self.go("--transfer-hours", "0.0001", feed=False)[0], 3)        # also after a new start
        self.assertEqual(self.played(), ["75S"])
        name = next(self.out.glob("hours-*")).name
        (self.state / "refused" / name).write_text("odd")
        code, out = self.go(feed=False)
        self.assertEqual(code, 3)
        self.assertIn(f"refused {name}: odd", out)

    def test_little_space_stops_it(self):
        with mock.patch.object(hours_run, "SPARE_BYTES", 1e18):
            code, out = self.go()
        self.assertEqual((code, self.played()), (3, []))
        self.assertIn("GB free", out)

    def test_a_signal_ends_it(self):
        threading.Timer(1.5, os.kill, (os.getpid(), signal.SIGTERM)).start()
        with mock.patch.dict(os.environ, PLAYER_SLEEP="30"):
            began = time.monotonic()
            code, out = self.go()
        self.assertEqual(code, 1, out)
        self.assertLess(time.monotonic() - began, 10)
        self.assertTrue(any(self.out.glob("*/rx-1-run.json")))
        self.assertEqual(list(self.out.glob("*/sent.jsonl")), [])

    def test_a_signal_ends_the_wait(self):
        threading.Timer(2, os.kill, (os.getpid(), signal.SIGTERM)).start()
        self.assertEqual(self.go(feed=False)[0], 1)

    def test_a_rehearsal_does_not_count_as_sent(self):
        class Air:
            port, quit, fpga, starved = 5, False, mock.Mock(underruns=0), 0
        with mock.patch.object(bench_run, "simulated", lambda: (Air(), os.open("/dev/null", os.O_RDONLY))):
            code, out = self.go("--modes", "75S", how="--rehearse")
        self.assertEqual(code, 0, out)
        self.assertNotIn("pinctrl", (self.d / "calls").read_text())
        self.assertEqual(self.go("--modes", "75S")[0], 0)
        self.assertEqual(self.played(), ["75S"] * 2)

    def test_refused_before_anything_is_sent(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            hours_run.main([str(self.set), "--transmit", "--dummy-load-confirmed", "--tx-freq", "10000000", "--out-dir", str(self.out)])
        self.assertEqual(self.go("--modes", "9600S")[0], 2)
        self.assertEqual(self.go("--modes", "75S")[0], 0)
        line = json.loads((self.set / "75S.json").read_text())
        (self.set / "75S.json").write_text(json.dumps({**line, "sha256": "0"}))
        code, out = self.go()
        self.assertEqual(code, 2)
        self.assertIn("another file", out)

    def test_a_damaged_file_is_not_sent(self):
        with open(self.set / "75S.wav", "ab") as f:
            f.write(b"x")
        self.assertEqual((self.go()[0], self.played()), (3, []))

    def test_plan(self):
        self.go("--modes", "75S")
        code, out = self.go(how="--plan")
        self.assertEqual(code, 0)
        self.assertIn("1 modes sent as a whole hour: 75S", out)
        self.assertIn("2 modes to send", out)

    def test_the_unit(self):
        text = (HERE / "hours-run.service").read_text()
        u = dict(x.split("=", 1) for x in text.splitlines() if "=" in x and not x.startswith("#"))
        self.assertNotIn("[Install]\n", text)
        self.assertNotIn("WantedBy", u)
        self.assertNotIn("confirmed", u["ExecStart"])
        self.assertEqual((u["KillMode"], u["Restart"], u["LimitRTPRIO"], u["LimitMEMLOCK"]), ("process", "no", "20", "infinity"))
        self.assertTrue(u["EnvironmentFile"].startswith("/run/"))


class Pattern(unittest.TestCase):
    def test_2047(self):
        import numpy as np

        import bench_set
        p = "".join(map(str, bench_set.pattern(np)))
        self.assertEqual((len(p), p.count("1"), p[:11]), (2047, 1024, "1" * 11))
        twice = p + p
        self.assertEqual(len({twice[i:i + 11] for i in range(2047)}), 2047)              # the longest sequence of 11 stages
        self.assertTrue(all(int(twice[i]) == int(twice[i - 9]) ^ int(twice[i - 11]) for i in range(11, 4094)))
        for order in ("big", "little"):
            data = bench_set.pattern_bytes(np, 5000, order)
            bits = "".join(f"{b:08b}"[::1 if order == "big" else -1] for b in data)
            self.assertEqual(bits, (p * 20)[:40000])
            self.assertFalse(bench_set.holds_eom(np, data, order))
            eom = bytes.fromhex("4B65A5B2") if order == "big" else bytes(int(f"{b:08b}"[::-1], 2) for b in bytes.fromhex("4B65A5B2"))
            self.assertTrue(bench_set.holds_eom(np, data[:100] + eom, order))


if __name__ == "__main__":
    unittest.main()
