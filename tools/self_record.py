#!/usr/bin/env python3
"""One trial run: the radio's own receiver records while rb_play.py transmits into a dummy load.

    self_record.py FILE.wav --out-dir DIR --tx-freq HZ --dummy-load-confirmed [--rx-gain G]      THE REAL RADIO
    self_record.py FILE.wav --out-dir DIR --tx-freq HZ --dummy-load-confirmed --rehearse         a simulated radio

Makes DIR/self-UTC-NAME with: 10 s of noise before and 5 s after (before.raw, after.raw, unkeyed), the tap's file
of what the radio sent while the player ran (tap.bin, see rb_tap.py), monitor.jsonl, the player's log, the kernel
log and run.json. The drive is 0 and the peak 0.1; there are no options for them.

A timer of systemd resets the FPGA without this program, as in hours_run.py. It is taken away only if the player
ended with 0 or 6, its own cutoff was not needed and the level received afterwards is back within 6 dB of the level
before. That last check stands in for a second receiver: if it fails, the FPGA is reset at once.

Exit codes: 0 done, 1 interrupted, 2 refused before anything was sent, 3 a fault, 5 the level did not come back.
"""
import argparse
import datetime
import fcntl
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import rb_play  # noqa: E402
import rb_tx_load  # noqa: E402
from bench_run import CUT, NO_CUT, REAL_PORT, START_S, Fault, Interrupted, Refused, Timer, say  # noqa: E402

PLAYER, RX, TAP = HERE / "rb_play.py", HERE / "rb_rx.py", HERE / "rb_tap.py"
DRIVE, PEAK, DUTY = 0, 0.1, rb_play.MAX_DUTY                        # no options for drive and peak
CHECK_SHARE = 0.25                  # as hours_run.py: the player reads the whole file before key-up
CHECKS_S = 15                       # the second timer also waits for the check of the level after the player's end
BEFORE_S, AFTER_S = 10, 5           # unkeyed sessions for the noise and the check
TAP_AFTER_S = 5                     # the tap goes on this long after the player
LEVEL_DB = 6
FREE_BYTES = 4e9
MONITOR_S = 10
LOCK = "~/.self_record.lock"


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def service(name):
    r = subprocess.run(["systemctl", "is-active", name], capture_output=True, text=True, timeout=20)
    return r.stdout.strip()


def check_station():
    """Before anything on the real radio: the ALE scan is off, the radio program is on, and no cut is left."""
    for name in ("rb-ale-scan", "rb-ale-engine"):
        if (state := service(name)) in ("active", "activating", "reloading"):
            raise Refused(f"{name} is {state}: it uses the radio")
    for name in ("rb-driver", "rb-host"):
        if (state := service(name)) != "active":
            raise Refused(f"{name} is {state or 'not known'}, not active")
    if os.path.exists(mark := rb_tx_load.cut_mark(REAL_PORT)):
        raise Refused(f"{mark} exists: the FPGA was reset. Restart the Pi, or the driver and the radio program")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:      # rb_rx.hold_radio(), but let go again
        try:
            s.bind(f"\0rb_play.{REAL_PORT}")
        except OSError:
            raise Refused("the radio is in use: a player, a recorder or a cutoff is running") from None


def simulated_radio():
    from rb_play_selftest import LoadRadio
    return bench_run.simulated_radio(LoadRadio)


class Trial:
    def __init__(self, a):
        self.a, self.signum, self.air, self.tap, self.monitor = a, None, None, None, None
        self.timer = None                   # the armed timer that is to be taken away
        self.player = None
        self.run = {"file": a.file.name, "rehearse": a.rehearse, "rx_gain": a.rx_gain, "drive": DRIVE, "peak": PEAK,
                    "started": now(), "timer": "not armed", "steps": []}

    def signals(self):
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, _: setattr(self, "signum", n))

    def look(self):
        if self.signum:
            raise Interrupted(signal.Signals(self.signum).name)

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.look()
            time.sleep(min(left, 0.1))

    def step(self, name, code=None, **more):
        self.run["steps"].append({"step": name, "utc": now(), **({} if code is None else {"exit_code": code}), **more})
        self.save()

    def save(self):
        try:
            rb_play.write_json(str(self.folder / "run.json"), self.run)
        except OSError as e:
            say(f"run.json not written: {e}")

    def port(self):
        return self.air.port if self.a.rehearse else REAL_PORT

    # ---- the parts ----

    def receive(self, name, seconds):
        """An unkeyed session of rb_rx.py: (exit code, level in dBFS or None)."""
        out = self.folder / f"{name}.raw"
        command = [sys.executable, str(RX), "--freq", str(self.a.tx_freq), "--gain", str(self.a.rx_gain), "--seconds",
                   str(seconds), "--out", str(out), "--port", str(self.port())]
        level = None
        try:
            with open(self.folder / f"{name}.log", "w") as log:
                code = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, timeout=seconds + 30,
                                      start_new_session=True).returncode
            if not code:
                level = json.loads(Path(f"{out}.json").read_text())["power_dbfs"]
        except (OSError, ValueError, KeyError, subprocess.TimeoutExpired) as e:
            code = -1
            say(f"{name}: {e}")
        self.step(name, code, power_dbfs=level)
        return code, level

    def start_monitor(self):
        self.monitor = subprocess.Popen([sys.executable, str(HERE / "self_record.py"), "--monitor", str(self.folder)],
                                        stdin=subprocess.DEVNULL, start_new_session=True)

    def start_tap(self, seconds):
        command = ["sudo", "-n", sys.executable, str(TAP), "record", "--out", str(self.folder / "tap.bin"), "--port",
                   str(self.port()), "--seconds", str(seconds)]
        log = self.folder / "tap.log"
        with open(log, "w") as f:
            self.tap = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True)
        end = time.monotonic() + 20
        while "rb_tap: recording" not in log.read_text():
            self.look()
            if self.tap.poll() is not None or time.monotonic() > end:
                raise Fault("the tap does not record: see tap.log")
            time.sleep(0.05)
        self.step("tap ready")

    def watch_helpers(self):
        """A dead tap or monitor is reported. The player is not touched."""
        for name, p in (("tap", self.tap), ("monitor", self.monitor)):
            if p and p.poll() is not None and f"{name}_died" not in self.run:
                self.run[f"{name}_died"] = p.returncode
                say(f"THE {name.upper()} ENDED (exit code {p.returncode}); the transmission goes on")
                self.step(f"{name} died", p.returncode)

    def end(self, p, name):
        if not p:
            return None
        if p.poll() is None:
            p.send_signal(signal.SIGTERM)
            try:
                p.wait(15)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait(5)
        self.step(f"{name} ended", p.returncode)
        return p.returncode

    def rest(self):
        state = self.folder / "rest.json" if self.a.rehearse else Path("~/.rb_play_rest.json").expanduser()
        try:
            r = rb_play.Rest(str(state), DUTY)
            left = r.seconds_left()
            r.f.close()
        except (rb_play.RadioError, OSError) as e:
            raise Fault(str(e)) from e
        if left:
            say(f"resting {left:.0f} s (duty limit)")
        self.sleep(left)

    def player_command(self):
        a = self.a
        command = [sys.executable, str(PLAYER), "--tx-freq", str(a.tx_freq), "--drive", str(DRIVE), "--peak", str(PEAK),
                   "--duty", str(DUTY), "--rx-gain", str(a.rx_gain), "--log-dir", str(self.folder)]
        if a.dummy_load_confirmed:
            command.append("--dummy-load-confirmed")
        if a.rehearse:
            command += ["--port", str(self.air.port), "--cut-command", "true", "--state", str(self.folder / "rest.json")]
        return [*command, str(a.file)]

    # ---- the transmission, with the timer as in hours_run.py ----

    def arm(self, kind, seconds):
        timer = Timer(f"{self.name}-{kind}", NO_CUT if self.a.rehearse else CUT)
        timer.arm(math.ceil(seconds))
        self.run["timer"] = "armed"
        self.step(f"timer {kind} armed", seconds=math.ceil(seconds))
        return timer

    def play(self):
        """(exit code, the player's report or None). self.timer is left armed."""
        self.timer = self.arm("check", self.longest * (1 + CHECK_SHARE) + START_S)
        self.look()
        with open(self.folder / "player.log", "w") as log:
            self.player = p = subprocess.Popen(self.player_command(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                               stderr=log, text=True, start_new_session=True)
        self.step("player started")
        keyed = False
        try:
            while p.poll() is None:              # its one line of output fits in the pipe
                self.look()
                self.watch_helpers()
                if not keyed and any(self.folder.glob("rb_play_*.json")):     # written about a second before key-up
                    keyed = True
                    long, self.timer = self.timer, self.arm("key", self.longest + START_S + CHECKS_S)
                    long.cancel()
                if time.monotonic() > self.timer.end + 5:
                    raise Fault("the player did not end")
                time.sleep(0.05)
        except (Fault, Interrupted, OSError) as e:
            say(f"STOPPING THE PLAYER: {e}")
            self.run["stopped"] = str(e) or type(e).__name__
        finally:
            if p.poll() is None:
                p.terminate()                    # it unkeys, then ends
                try:
                    p.wait(10)
                except subprocess.TimeoutExpired:
                    p.kill()                     # then its cutoff cuts
                    p.wait(5)
        with p.stdout:
            out = p.stdout.read()
        self.step("player ended", p.returncode)
        try:
            return p.returncode, json.loads(out.splitlines()[-1])
        except (IndexError, ValueError):
            return p.returncode, None

    def cut_now(self):
        say("THE RECEIVED LEVEL IS NOT BACK. THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER")
        command = ["sudo", "-n", *(NO_CUT if self.a.rehearse else CUT)]
        code = -1
        for _ in range(3):
            try:
                code = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=5).returncode
            except (OSError, subprocess.TimeoutExpired) as e:
                say(f"cut command: {e}")
            if not code:
                break
            time.sleep(0.5)
        if not self.a.rehearse:
            try:                                 # as the player's cutoff does: no new run before a restart
                with open(rb_tx_load.cut_mark(REAL_PORT), "a") as f:
                    f.write(f"{now()} self_record.py cut\n")
            except OSError:
                pass
        self.step("cut at once", code)
        say("THE CUT COMMAND " + ("SUCCEEDED" if not code else "FAILED") + ". THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER")

    def kernel_log(self, since):
        try:
            with open(self.folder / "kernel.log", "w") as f:
                code = subprocess.run(["sudo", "-n", "journalctl", "-k", "--no-pager", "-o", "short-precise", f"--since=@{int(since)}"],
                                      stdin=subprocess.DEVNULL, stdout=f, stderr=f, timeout=30).returncode
        except (OSError, subprocess.TimeoutExpired) as e:
            code = -1
            say(f"kernel log: {e}")
        self.step("kernel log", code)

    # ---- the run ----

    def go(self):
        a = self.a
        try:
            source = rb_play.Source(str(a.file))
            self.longest = rb_play.longest_seconds([source])
            source.f.close()
        except rb_play.FileRefused as e:
            raise Refused(str(e)) from e
        if self.longest > rb_play.KEY_CEILING:
            raise Refused(f"{a.file.name} could stay keyed {self.longest:.0f} s, more than {rb_play.KEY_CEILING:.0f}")
        if not a.rehearse:
            check_station()
        lock = open(os.path.expanduser(LOCK), "a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another run of self_record.py is active") from None
        a.out_dir.mkdir(parents=True, exist_ok=True)
        if (free := shutil.disk_usage(a.out_dir).free) < FREE_BYTES:
            raise Refused(f"{free / 1e9:.1f} GB free, at least {FREE_BYTES / 1e9:.0f} are needed")
        stem = re.sub(r"[^A-Za-z0-9_-]", "-", a.file.stem)[:40]
        self.name = f"self-{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%S}-{stem}"
        self.folder = a.out_dir / self.name
        self.folder.mkdir()
        self.signals()
        since, code, result = time.time(), 3, "not sent"
        try:
            if a.rehearse:
                self.air = simulated_radio()
            self.rest()
            # The first session after the driver is loaded ignores the gain (docs/CHARACTERIZATION.md): one to throw away,
            # or the level before would not be that of the level after.
            if self.receive("first", 1)[0]:
                raise Fault("the radio does not receive: see first.log")
            before_code, before = self.receive("before", BEFORE_S)
            if before_code or before is None:
                raise Fault("no noise measurement before the run: see before.log")
            self.look()
            self.start_monitor()
            self.start_tap(math.ceil(self.longest * (1 + CHECK_SHARE) + START_S + 60))     # it ends even if this program dies
            player_code, report = self.play()
            self.run.update(player_exit=player_code, cutoff=report and report.get("cutoff"),
                            player_result=report and report.get("result"))
            try:
                end = time.monotonic() + TAP_AFTER_S
                while time.monotonic() < end:
                    self.watch_helpers()
                    time.sleep(0.1)
            finally:
                self.run["tap_exit"] = self.end(self.tap, "tap")
            after_code, after = self.receive("after", AFTER_S)
            back = not after_code and after is not None and abs(after - before) <= LEVEL_DB
            self.run.update(level_before_dbfs=before, level_after_dbfs=after, level_back=back)
            if not back:
                self.cut_now()
                code, result = 5, "the level did not come back: THE RADIO MAY STILL BE KEYED"
            elif self.signum:
                code, result = 1, f"interrupted by {signal.Signals(self.signum).name}"
            elif player_code not in (0, 6) or not report or report.get("cutoff") != "not needed" or "stopped" in self.run:
                result = f"the player ended with exit code {player_code}, cutoff {self.run['cutoff']}"
            else:
                self.timer.cancel()
                self.run["timer"] = "cancelled"
                code, result = 0, "ok" if player_code == 0 else "ok, with underruns"
                if "tap_died" in self.run or self.run["tap_exit"]:
                    code, result = 3, "sent, but the tap failed: see tap.log"
                elif "monitor_died" in self.run:
                    result += "; the monitor died"
        except Interrupted as e:
            code, result = 1, f"interrupted by {e}"
        except (Fault, Refused, OSError) as e:
            code, result = 3, str(e)
        finally:
            if self.tap and "tap_exit" not in self.run:
                self.run["tap_exit"] = self.end(self.tap, "tap")
            self.end(self.monitor, "monitor")
            if self.air:
                self.air.quit = True
            self.kernel_log(since)
        if self.run["timer"] == "armed":
            say("The timer stays armed. In a rehearsal it does nothing." if a.rehearse else
                f"The cut timer stays armed and resets the FPGA within {max(0, self.timer.end - time.monotonic()):.0f} s.")
        self.run.update(result=result, exit_code=code, ended=now())
        self.save()
        say(f"{'REHEARSAL, nothing was transmitted. ' if a.rehearse else ''}{result}. Files: {self.folder}")
        lock.close()
        return code


# ---- the monitor, a process of its own ----

def cpu_times():
    with open("/proc/stat") as f:
        rows = [list(map(int, x.split()[1:])) for x in f if re.match(r"cpu\d", x)]
    return [(sum(r[:8]), r[3] + r[4]) for r in rows]


def monitor(folder):
    folder = Path(folder)
    probe = folder / ".probe"
    last, parent = cpu_times(), os.getppid()
    with open(folder / "monitor.jsonl", "a") as out:
        time.sleep(1)                       # the first CPU figures need a time to be taken over
        while os.getppid() == parent:
            line = {"utc": now()}
            cpu = cpu_times()
            line["cpu_percent"] = [round(100 * (1 - (i1 - i0) / max(1, t1 - t0))) for (t0, i0), (t1, i1) in zip(last, cpu)]
            last = cpu
            try:
                line["temp_c"] = int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000
            except (OSError, ValueError):
                line["temp_c"] = None
            try:
                line["throttled"] = subprocess.run(["vcgencmd", "get_throttled"], capture_output=True, text=True,
                                                   timeout=5).stdout.strip().partition("=")[2] or None
            except (OSError, subprocess.TimeoutExpired):
                line["throttled"] = None
            with open("/proc/meminfo") as f:
                line["free_mb"] = next(int(x.split()[1]) // 1024 for x in f if x.startswith("MemAvailable"))
            began = time.monotonic()
            with open(probe, "wb") as f:
                f.write(bytes(4096))
                f.flush()
                os.fsync(f.fileno())
            line["disk_write_ms"] = round((time.monotonic() - began) * 1000, 1)
            out.write(json.dumps(line) + "\n")
            out.flush()
            time.sleep(MONITOR_S)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--monitor"]:
        os.nice(5)
        monitor(argv[1])
        return 0
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    p.add_argument("file", type=Path, help="WAV to send")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--tx-freq", type=int, required=True, help="Hz")
    p.add_argument("--dummy-load-confirmed", action="store_true", help="passed on to the player: load on RF-OUT, no antenna")
    p.add_argument("--rx-gain", type=int, default=-12, help="-12 to 48 dB (default -12)")
    p.add_argument("--rehearse", action="store_true", help="simulated radio; the cut command and the timer do nothing")
    a = p.parse_args(argv)
    if not a.rehearse and not a.dummy_load_confirmed:
        p.error("--dummy-load-confirmed is required")
    if not -12 <= a.rx_gain <= 48:
        p.error("--rx-gain must be -12 to 48")
    if not 1_800_000 <= a.tx_freq <= 30_000_000:
        p.error("--tx-freq must be 1.8 to 30 MHz")
    a.file, a.out_dir = a.file.resolve(), a.out_dir.resolve()
    try:
        return Trial(a).go()
    except (Refused, Fault, OSError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
