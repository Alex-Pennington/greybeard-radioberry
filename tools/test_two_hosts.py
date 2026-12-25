#!/usr/bin/env python3
"""Tests for hours_run.py with the recorder on a second computer: rec_link.py and rec_host.py. No network, no receiver: ssh is a
stand-in that runs the real rec_host.py on this computer, with a stand-in for rx_record.py beside it."""
import contextlib
import datetime
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hours_run  # noqa: E402
import rec_host  # noqa: E402
import rec_link  # noqa: E402
import test_hours_run  # noqa: E402

# Relays to the command on this computer. Files in STUB_DIR make it fail:
#   down     no connection            drop     lose it while the player sends; its text "down" then keeps it lost
#   cut-get  break off one copy       bad-get  damage one copy
#   skew     seconds added to the other clock                                full     the other disk has 1 MB free
SSH = r"""
import glob, json, os, select, shlex, subprocess, sys
d = os.environ["STUB_DIR"] + "/"
def sends():
    return glob.glob(d + "armed-*-key")         # the runner has seen that the player is about to key
command = shlex.split(sys.argv[-1])
what = command[2]
open(d + "ssh", "a").write(json.dumps(sys.argv[1:]) + "\n")
if os.path.exists(d + "down"):
    print("ssh: connect to host recorder port 22: No route to host", file=sys.stderr)
    sys.exit(255)
data = what == "get" and command[-1].endswith(".cs24_32")
p = subprocess.Popen(["sh", "-c", "exec " + sys.argv[-1]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
inputs = [0, p.stdout.fileno()]
while p.stdout.fileno() in inputs:
    ready = select.select(inputs, [], [], 0.05)[0]
    if what == "record" and os.path.exists(d + "drop") and sends():
        if open(d + "drop").read() == "down":
            open(d + "down", "w").close()
        os.unlink(d + "drop")
        sys.exit(255)
    if 0 in ready:
        got = os.read(0, 4096)
        if got:
            p.stdin.write(got)
            p.stdin.flush()
        else:
            p.stdin.close()
            inputs.remove(0)
    if p.stdout.fileno() in ready:
        got = os.read(p.stdout.fileno(), 65536)
        if not got:
            inputs.remove(p.stdout.fileno())
            continue
        if data and os.path.exists(d + "cut-get"):
            os.unlink(d + "cut-get")
            os.write(1, got[:100])
            sys.exit(255)
        if data and os.path.exists(d + "bad-get"):
            os.unlink(d + "bad-get")
            got = bytes([got[0] ^ 1]) + got[1:]
        if what == "clock" and os.path.exists(d + "skew") and got != b"ready\n":
            got = b"%f\n" % (float(got) + float(open(d + "skew").read()))
        if what == "check" and os.path.exists(d + "full"):
            got = json.dumps({**json.loads(got), "free": 1e6}).encode()
        os.write(1, got)
sys.exit(p.wait())
"""
# The recorder on the other computer. Closes its files at SIGTERM. "gap": seconds from now of a gap, once. "die": end without
# closing, once the player sends. RECORDED_S: the length it reports.
RECORDER = r"""
import datetime, glob, hashlib, json, os, signal, sys, time
d, stub = sys.argv[sys.argv.index("--out-dir") + 1], os.environ["STUB_DIR"]
open(stub + "/recorder", "w").write(" ".join(sys.argv[1:]))
base = d + "/rx-1"
data = os.urandom(100000)
start = datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=1)
def write(path, value):
    with open(path + ".part", "w") as f:
        f.write(json.dumps(value))
    os.rename(path + ".part", path)
def end(*_):
    os.rename(base + "-00000.cs24_32.part", base + "-00000.cs24_32")
    write(base + "-00000.cs24_32.json", {"sha256": hashlib.sha256(data).hexdigest()})
    if os.environ.get("NOT_CLOSED"):
        open(base + "-00001.cs24_32.part", "wb").write(data)
    write(base + "-run.json", {"start_utc": start.isoformat(), "seconds": float(os.environ.get("RECORDED_S", 3600))})
    print("rx_record: closed", flush=True)
    sys.exit(0)
signal.signal(signal.SIGTERM, end)
open(base + "-00000.cs24_32.part", "wb").write(data)
if os.path.exists(stub + "/gap"):
    at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=float(open(stub + "/gap").read()))
    os.unlink(stub + "/gap")
    print("rx_record: GAP at sample 5, " + at.isoformat() + ": 480, injected", flush=True)
while True:
    time.sleep(0.02)
    if os.path.exists(stub + "/die") and glob.glob(stub + "/armed-*-key"):
        os.unlink(stub + "/die")
        sys.exit(2)
"""


def recorders(under):
    """Processes of a recorder that writes into a folder under this one."""
    return [p for p in os.listdir("/proc") if p.isdigit() and
            any(x.startswith(f"{under}/hours-") for x in rec_host.arguments(p))]


class TwoHosts(unittest.TestCase):
    lines = test_hours_run.Hours.lines
    go_there = test_hours_run.Hours.go
    armed = test_hours_run.Hours.armed
    played = test_hours_run.Hours.played

    def setUp(self):
        test_hours_run.Hours.setUp(self)
        self.tools, self.kept = self.d / "there" / "tools", self.d / "there" / "rec"
        (self.tools / "sdrplay" / "build").mkdir(parents=True)
        shutil.copy(HERE / "rec_host.py", self.tools)
        (self.tools / "rx_record.py").write_text(RECORDER)
        (self.tools / "rb_rx.py").touch()
        (self.tools / "sdrplay" / "build" / "sdrplay_iq").touch()
        (self.d / "ssh.py").write_text(SSH)
        p = mock.patch.object(rec_link, "SSH", [sys.executable, str(self.d / "ssh.py")])
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(self.no_recorder_is_left)

    def options(self):
        return ["--recorder-host", "RECORDER", "--recorder-tools", str(self.tools), "--recorder-dir", str(self.kept)]

    def go(self, *extra, **how):
        # A short time for the transfer: a test that goes wrong must fail, not wait for hours.
        return self.go_there("--transfer-hours", "0.02", *self.options(), *extra, **how)

    def no_recorder_is_left(self):
        end = time.monotonic() + 10
        while recorders(self.kept) and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(recorders(self.kept), [])

    def there(self):
        return sorted(p.name for p in self.kept.glob("hours-*"))

    def markers(self):
        return sorted(p.name for p in self.out.glob(".on-recorder/*"))

    def folders(self, mode="*"):
        return sorted(self.out.glob(f"hours-*-{mode}"))

    def assert_complete(self, folder):
        data = folder / "rx-1-00000.cs24_32"
        self.assertTrue(rec_link.right(data, Path(f"{data}.json")), folder)
        report = folder / "rx-1-run.json"
        json.loads(report.read_text())
        self.assertEqual(list(folder.glob("*.part")), [])
        for other in folder.iterdir():                  # the run report came last
            if other.name not in ("not-counted.jsonl",):
                self.assertLessEqual(other.stat().st_mtime_ns, report.stat().st_mtime_ns, other.name)

    def test_a_normal_run(self):
        code, out = self.go()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.played(), ["75S", "75L", "D1U"])
        for folder in self.folders():
            self.assert_complete(folder)
            self.assertIn("rx_record: closed", (folder / "recorder.log").read_text())
            self.assertNotIn("rec_host", (folder / "recorder.log").read_text())
            clock = json.loads((folder / "clock.json").read_text())
            self.assertEqual(sorted(clock), ["after", "before"])
            self.assertLess(abs(clock["before"]["offset_s"]), 0.05)
        self.assertEqual((self.there(), self.markers()), ([], []))
        self.assertIn("--source sdrplay --freq 10000000", (self.d / "recorder").read_text())
        for call in map(json.loads, self.lines("ssh")):
            self.assertIn("BatchMode=yes", call)
            self.assertIn("ServerAliveCountMax=8", call)
            self.assertEqual(call[-3:-1], ["--", "RECORDER"])
        self.assertEqual(self.go()[0], 0)
        self.assertEqual(len(self.played()), 3)

    def test_a_gap_on_the_recorder(self):
        (self.d / "gap").write_text("1.5")
        code, out = self.go("--modes", "75S")
        self.assertEqual((code, len(self.played())), (0, 2), out)
        self.assertIn("GAP at sample 5", out)
        for folder in self.folders():
            self.assert_complete(folder)
        self.assertEqual(self.there(), [])

    def test_the_times_of_a_gap_are_put_on_the_players_clock(self):
        began = datetime.datetime(2026, 12, 24, 12, tzinfo=datetime.timezone.utc)
        line = dict(start=began.isoformat(), length_s=3601.0)

        def gap(at):
            text = (began + datetime.timedelta(seconds=at)).isoformat(timespec="microseconds")
            (self.d / "recorder.log").write_text(f"rx_record: GAP at sample 5, {text}: 32, lost\n")
            return bool(hours_run.gap_inside(self.d, line))
        clock = {"offset_s": 10.0, "uncertainty_s": 0.02}
        rec_link.write(self.d / "clock.json", {"before": clock, "after": {**clock, "offset_s": 10.06}})
        # offset 10.03, margin 0.2 + 0.02 + 0.03
        self.assertEqual([gap(10.03 - 0.3), gap(10.03 - 0.23), gap(10.03 + 3601.23), gap(10.03 + 3601.3), gap(1800)],
                         [False, True, True, False, True])

    def test_clocks_apart(self):
        for skew in ("0.5", "-0.5"):
            (self.d / "skew").write_text(skew)
            code, out = self.go()
            self.assertEqual((code, self.played()), (3, []), out)
            self.assertIn("the clocks of the two computers", out)
        (self.d / "skew").write_text("0.05")
        self.assertEqual(self.go("--modes", "75S")[0], 0)

    def test_little_space_on_the_recorder(self):
        (self.d / "full").touch()
        code, out = self.go()
        self.assertEqual((code, self.played()), (3, []), out)
        self.assertIn("GB free on the recorder host", out)

    def test_the_receiver_is_busy(self):
        shutil.copy("/bin/sleep", self.d / "sdrplay_iq")
        other = subprocess.Popen([str(self.d / "sdrplay_iq"), "60"])
        try:
            code, out = self.go()
            self.assertEqual((code, self.played()), (3, []), out)
            self.assertIn(f"sdrplay_iq (process {other.pid})", out)
            self.assertIsNone(other.poll())             # it was not stopped
            r = subprocess.run([sys.executable, str(self.tools / "rec_host.py"), "record", str(self.kept), "hours-20260101T000000_000000-75S",
                                "5"], capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, rec_host.NOT_STARTED, r.stdout)
            self.assertEqual(self.there(), [])
        finally:
            other.kill()
            other.wait()

    def test_the_connection_is_lost_while_it_sends(self):
        (self.d / "drop").write_text("down")
        with mock.patch.dict(os.environ, PLAYER_SLEEP="30"):
            began = time.monotonic()
            code, out = self.go("--modes", "75S")
        self.assertEqual(code, 3, out)
        self.assertLess(time.monotonic() - began, 20)
        self.assertIn("exit code 255", out)
        self.assertEqual(self.armed(), ["key"])
        self.no_recorder_is_left()
        first = self.folders()[0]
        self.assertEqual((self.there(), self.markers()), ([first.name], [first.name]))
        self.assertEqual(list(first.glob("rx-*")) + list(first.glob("sent.jsonl")), [])
        code, out = self.go("--modes", "75S")          # still no connection: nothing is sent
        self.assertEqual((code, len(self.played())), (3, 1), out)
        (self.d / "down").unlink()
        next(self.d.glob("armed-*")).unlink()
        code, out = self.go("--modes", "75S")
        self.assertEqual((code, len(self.played())), (0, 2), out)
        for folder in self.folders():
            self.assert_complete(folder)
        self.assertEqual((self.there(), self.markers()), ([], []))

    def test_the_recorder_dies(self):
        (self.d / "die").touch()
        with mock.patch.dict(os.environ, PLAYER_SLEEP="30"):
            began = time.monotonic()
            code, out = self.go("--modes", "75S")
        self.assertEqual(code, 3, out)
        self.assertLess(time.monotonic() - began, 20)
        self.assertIn("the recorder ended with exit code 2", out)
        self.assertEqual(self.armed(), ["key"])
        self.assertIn("did not close these files", out)
        name = self.folders()[0].name
        self.assertEqual([p.name for p in (self.kept / name).iterdir()], ["rx-1-00000.cs24_32.part"])
        self.assertEqual(self.markers(), [])
        next(self.d.glob("armed-*")).unlink()
        self.assertEqual(self.go("--modes", "75S")[0], 0)
        self.assertEqual(len(self.played()), 2)

    def interrupted_copy(self, fault, said):
        (self.d / fault).touch()
        code, out = self.go("--modes", "75S")
        self.assertEqual(code, 3, out)
        self.assertIn(said, out)
        folder = self.folders()[0]
        self.assertEqual(list(folder.glob("rx-*-run.json")), [])
        self.assertEqual((self.there(), self.markers()), ([folder.name], [folder.name]))
        self.assertTrue((self.kept / folder.name / "rx-1-00000.cs24_32").exists())
        code, out = self.go(how="--plan")
        self.assertIn(f"is fetched first: {folder.name}", out)
        code, out = self.go("--modes", "75S")
        self.assertEqual((code, self.played()), (0, ["75S"]), out)          # fetched, and not sent again
        self.assert_complete(folder)
        self.assertEqual((self.there(), self.markers()), ([], []))

    def test_a_copy_that_breaks_off(self):
        self.interrupted_copy("cut-get", "is not fetched whole")

    def test_a_copy_with_a_wrong_hash(self):
        self.interrupted_copy("bad-get", "does not have the SHA-256")

    def test_without_the_recorder_host_it_does_not_send_that_hour_again(self):
        (self.d / "cut-get").touch()
        self.go("--modes", "75S")
        code, out = self.go_there("--modes", "75S")
        self.assertEqual((code, self.played()), (2, ["75S"]), out)
        self.assertIn("may still be on the recorder host", out)

    def test_a_recording_that_ended_early_does_not_count(self):
        with mock.patch.dict(os.environ, RECORDED_S="1.5"):
            code, out = self.go("--modes", "75S")
        self.assertEqual((code, len(self.played())), (3, 3), out)
        self.assertIn("does not cover the whole transmission", out)

    def test_a_report_with_a_file_that_was_not_closed_does_not_count(self):
        with mock.patch.dict(os.environ, NOT_CLOSED="1"):
            code, out = self.go("--modes", "75S")
        self.assertEqual((code, len(self.played())), (3, 3), out)
        self.assertIn("did not close these files", out)
        for folder in self.folders():
            self.assertEqual(list(folder.glob("rx-*-run.json")), [])
            self.assertEqual(sorted(p.name for p in (self.kept / folder.name).iterdir()), ["rx-1-00001.cs24_32.part", "rx-1-run.json"])
        self.assertEqual(self.markers(), [])

    def test_a_signal_to_the_runner(self):
        threading.Timer(3, os.kill, (os.getpid(), signal.SIGTERM)).start()
        with mock.patch.dict(os.environ, PLAYER_SLEEP="30"):
            began = time.monotonic()
            code, out = self.go("--modes", "75S")
        self.assertEqual(code, 1, out)
        self.assertLess(time.monotonic() - began, 15)
        self.assertIn("the same command fetches it", out)
        self.no_recorder_is_left()
        first = self.folders()[0]
        self.assertEqual(self.there(), [first.name])
        self.assertTrue((self.kept / first.name / "rx-1-run.json").exists())
        code, out = self.go("--modes", "75S")
        self.assertEqual((code, len(self.played())), (0, 2), out)
        self.assert_complete(first)
        self.assertEqual((self.there(), self.markers()), ([], []))

    def start_by_hand(self, silence):
        name = "hours-20260101T000000_000000-75S"
        p = subprocess.Popen([sys.executable, str(self.tools / "rec_host.py"), "record", str(self.kept), name, silence],
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        while (line := p.stdout.readline()) != "rec_host: WRITING\n":
            self.assertTrue(line)
        return p, self.kept / name

    def test_silence_ends_the_recorder(self):
        p, folder = self.start_by_hand("2")             # the connection stays open and says nothing
        self.assertEqual(p.wait(20), 0)
        self.assertTrue((folder / "rx-1-run.json").exists())
        self.assertIn("nothing was heard", p.stdout.read())

    def test_the_end_of_the_connection_ends_the_recorder(self):
        p, folder = self.start_by_hand("60")
        p.stdin.close()
        self.assertEqual(p.wait(20), 0)
        self.assertTrue((folder / "rx-1-run.json").exists())

    def test_the_recorder_does_not_outlive_a_killed_rec_host(self):
        p, folder = self.start_by_hand("60")
        p.kill()
        p.wait()
        self.no_recorder_is_left()
        self.assertTrue((folder / "rx-1-run.json").exists())

    def test_only_files_of_an_hour_can_be_named(self):
        for command in (["delete", str(self.kept), "hours-20260101T000000_000000-75S", "../x"],
                        ["delete", str(self.kept), "..", "rx-1"], ["get", str(self.kept), "hours-20260101T000000_000000-75S", "/etc/passwd"]):
            with self.assertRaises(SystemExit):
                rec_host.main(command)

    def test_the_options(self):
        for extra, how in ((["--recorder-host", "RECORDER"], "--transmit"), (self.options(), "--rehearse")):
            code, out = self.go_there(*extra, how=how)
            self.assertEqual((code, self.played()), (2, []), out)


if __name__ == "__main__":
    unittest.main()
