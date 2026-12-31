#!/usr/bin/env python3
"""One trial run: the radio's own receiver records while rb_play.py transmits into a dummy load.

    self_record.py FILE.wav --out-dir DIR --tx-freq HZ --dummy-load-confirmed [--rx-gain G]      THE REAL RADIO
    self_record.py FILE.wav --out-dir DIR --tx-freq HZ --dummy-load-confirmed --rehearse         a simulated radio
    self_record.py --tone-shot --tx-freq HZ --rx-gain G --out-dir DIR --dummy-load-confirmed [--rehearse]

Makes DIR/self-UTC-NAME with: 10 s of noise before and 5 s after (before.raw, after.raw, unkeyed), the tap's file
of what the radio sent while the player ran (tap.bin, see rb_tap.py), monitor.jsonl, the player's log, the kernel
log and run.json. The drive is 0 and the peak 0.1; there are no options for them. A real run needs --rx-gain.

--tone-shot sends one tone of 1233 Hz for 5 s with rb_tx_load.py instead of the player and the tap, to shot.iq, with the
same checks before and after and a timer of 60 s.

A timer of systemd resets the FPGA without this program, as in hours_run.py. It is taken away only if the player
ended with 0 or 6, its own cutoff was not needed, the level received while keyed was at least 20 dB above the level
before, and the level afterwards is back within 6 dB of it. The last two stand in for a second receiver. They show that no
carrier was heard after the end, not that the radio unkeyed. (In a rehearsal the simulated radio's signal does not change
with the key, so the level while keyed is not checked.) The FPGA is reset at once if the level does not come back, or if
the player was ended by a signal, gave no report, or does not say "cutoff not needed" or "fired and the cut command
succeeded".

Exit codes: 0 done, 1 interrupted, 2 refused before the player was started, 3 a fault, 5 the level did not come back.
"""
import argparse
import contextlib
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
import rb_tap  # noqa: E402
import rb_tx_load  # noqa: E402
from bench_run import CUT, NO_CUT, REAL_PORT, START_S, Fault, Interrupted, Refused, Timer  # noqa: E402

PLAYER, RX, TAP, TX = HERE / "rb_play.py", HERE / "rb_rx.py", HERE / "rb_tap.py", HERE / "rb_tx_load.py"
DRIVE, PEAK, DUTY = 0, 0.1, rb_play.MAX_DUTY                        # no options for drive and peak
CHECK_SHARE = 0.25                  # as hours_run.py: the player reads the whole file before key-up
CHECKS_S = 15                       # the second timer also waits for the check of the level after the player's end
BEFORE_S, AFTER_S = 10, 5           # unkeyed sessions for the noise and the check
TAP_AFTER_S = 5                     # the tap goes on this long after the player
LEVEL_DB = 6
HEARD_DB = 12                       # the level while keyed, above the level before
SKIP_S, HEARD_S = 0.5, 2            # where in the transmission the level while keyed is measured
SHOT_TONE, SHOT_KEY_S, SHOT_TIMER_S = 1233, 5, 60
RATE, FULL_SCALE = 48000, 2**23
FREE_BYTES = 4e9
MONITOR_S = 10
LOCK = "~/.self_record.lock"


def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def tell(path, line):
    rb_tx_load.tell(path, line)


def say(text):
    """To the terminal or the log, from a thread of its own: a full disk or a dead or stopped terminal neither fails
    nor holds up this program."""
    tell(None, f"{datetime.datetime.now(datetime.timezone.utc):%H:%M:%S} {text}")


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
    r = subprocess.run(["systemctl", "list-units", "--type=timer", "--state=active", "--no-legend", "--plain",
                        "self-*", "hours-*", "bench-*"], capture_output=True, text=True, timeout=20)
    if r.returncode:
        raise Refused(f"the list of timers is not known: {r.stderr.strip()}")
    if timers := [line.split()[0] for line in r.stdout.splitlines() if line.strip()]:
        raise Refused(f"a cut timer of an earlier run is active: {', '.join(timers)}")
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
        self.player = self.report = self.cut_code = self.warned = None
        self.log_at, self.log_part = 0, b""
        self.run = {"file": "tone shot" if a.tone_shot else a.file.name, "rehearse": a.rehearse, "rx_gain": a.rx_gain, "drive": DRIVE, "peak": PEAK,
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
        try:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
                try:
                    p.wait(15)
                except subprocess.TimeoutExpired:
                    p.kill()
                    p.wait(5)
        except (OSError, subprocess.TimeoutExpired) as e:      # must not stop what follows
            say(f"the {name} could not be ended: {e}")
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

    def shot_command(self):
        a = self.a
        command = [sys.executable, str(TX), "--tx-freq", str(a.tx_freq), "--rx-freq", str(a.tx_freq), "--drive", str(DRIVE),
                   "--amp", str(PEAK), "--tone", str(SHOT_TONE), "--key", str(SHOT_KEY_S), "--gain", str(a.rx_gain),
                   "--out", str(self.folder / "shot.iq"), "--port", str(self.port())]
        if a.dummy_load_confirmed:
            command.append("--dummy-load-confirmed")
        if a.rehearse:
            command += ["--cut-command", "true"]
        return command

    # ---- the transmission, with the timer as in hours_run.py ----

    def arm(self, kind, seconds):
        timer = Timer(f"{self.name}-{kind}", NO_CUT if self.a.rehearse else CUT)
        timer.arm(math.ceil(seconds))
        self.run["timer"] = "armed"
        self.step(f"timer {kind} armed", seconds=math.ceil(seconds))
        return timer

    def follow(self):
        """Show what is new in the player's log, and keep a warning that it runs without real time or locked memory."""
        while True:
            try:
                with open(self.folder / "player.log", "rb") as f:
                    f.seek(self.log_at)
                    data = f.read(65536)
            except OSError:
                return
            if not data:
                return
            self.log_at += len(data)
            *lines, self.log_part = (self.log_part + data).split(b"\n")
            for line in lines:
                text = line.decode(errors="replace")
                say(f"player: {text}")
                if not self.a.rehearse and (m := re.search(r"WARNING: (real_time_priority|memory_locked): NO", text)):
                    self.warned = f"the player runs without {m[1]}"

    def play(self):
        """Start the player (or the tone shot), watch it and end it. self.report is its report, or None. self.timer is left
        armed."""
        shot = self.a.tone_shot
        self.timer = self.arm("shot", SHOT_TIMER_S) if shot else \
            self.arm("check", self.longest * (1 + CHECK_SHARE) + START_S)
        self.look()
        command = self.shot_command() if shot else self.player_command()
        with open(self.folder / "player.log", "w") as log:
            self.player = p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                               stderr=log, text=True, start_new_session=True)
        self.step("player started")
        keyed = shot                             # the shot has one short timer
        try:
            while p.poll() is None:              # its one line of output fits in the pipe
                self.look()
                self.watch_helpers()
                self.follow()
                if self.warned:
                    raise Fault(self.warned)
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
                    with contextlib.suppress(subprocess.TimeoutExpired):
                        p.wait(5)
        # Before anything that a hung disk could hold up: the log and run.json come after the cut.
        self.report = self.read_report(p, shot)
        if self.must_cut():
            self.cut_now()
        p.stdout.close()
        self.follow()
        if self.warned:
            self.run.setdefault("stopped", self.warned)
        self.step("player ended", p.returncode)

    @staticmethod
    def read_report(p, shot):
        """The player's one line, or None. Never waits for the end of the pipe: the player's cutoff process has a copy of
        it, and keeps it open for as long as its cuts fail."""
        if p.returncode is None or p.returncode < 0:
            return None
        data = b""
        try:
            os.set_blocking(p.stdout.fileno(), False)
            while more := os.read(p.stdout.fileno(), 65536):
                data += more
        except OSError:                          # nothing more in it now
            pass
        try:
            report = json.loads(data.splitlines()[-1])
            if shot:                             # rb_tx_load.py prints this only if its cutoff was not needed
                report = {"cutoff": "not needed", "result": "ok"} if p.returncode == 0 and "key_end_sample" in report else None
            return report if isinstance(report, dict) else None
        except (IndexError, ValueError, TypeError):
            return None

    def cutoff_cut(self):
        """The player's own cutoff says that its cut command succeeded."""
        r = self.report or {}
        return r.get("cutoff") == "fired" and r.get("cut_command_succeeded") is True

    def must_cut(self):
        """True unless the player says, having ended by itself, that no cut is needed or that one has succeeded."""
        code, r = self.player.returncode, self.report
        if code is None or code < 0 or not r:
            return True
        return not (r.get("cutoff") == "not needed" or self.cutoff_cut())

    def cut_now(self):
        """Cut first and report afterwards: a report that fails must not keep the FPGA from being reset."""
        command = ["sudo", "-n", *(NO_CUT if self.a.rehearse else CUT)]
        code, errors = -1, []
        for _ in range(3):
            try:
                code = subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=5).returncode
            except (OSError, subprocess.TimeoutExpired) as e:
                errors.append(f"cut command: {e}")
            if not code:
                break
            time.sleep(0.5)
        if not self.a.rehearse:
            try:                                 # as the player's cutoff does: no new run before a restart
                with open(rb_tx_load.cut_mark(REAL_PORT), "a") as f:
                    f.write(f"{now()} self_record.py cut\n")
            except OSError:
                pass
        self.cut_code = code
        for text in errors:
            say(text)
        say("THE FPGA WAS CUT AT ONCE. THE CUT COMMAND " + ("SUCCEEDED" if not code else "FAILED")
            + ". THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER")
        self.step("cut at once", code)

    # ---- the level while keyed ----

    def keyed_level(self):
        """The level received while keyed in dBFS, from a few seconds of the recording, or None."""
        try:
            iq = self.shot_samples() if self.a.tone_shot else self.tap_samples()
            mean_sq = float((iq.astype(float) ** 2).sum()) / len(iq) if len(iq) >= RATE // 4 else 0
            return round(10 * math.log10(mean_sq / FULL_SCALE**2), 2) if mean_sq else None
        except (OSError, ValueError, KeyError, TypeError, IndexError) as e:
            say(f"level while keyed: {e}")
            return None

    def shot_samples(self):
        import numpy as np
        path = self.folder / "shot.iq"
        meta = json.loads(Path(f"{path}.json").read_text())
        begin = meta["key_start_sample"] + int(SKIP_S * RATE)
        count = max(0, min(int(HEARD_S * RATE), meta["key_end_sample"] - int(0.1 * RATE) - begin))
        return np.fromfile(path, "<i4", 2 * count, offset=8 * begin).reshape(-1, 2)

    def tap_samples(self):
        """What the radio sent from SKIP_S after the first keyed packet that the player sent. tap.bin.tx says when that was;
        only its beginning is read, and of tap.bin only the records of that time."""
        import numpy as np
        size = rb_tap.RECORD_TX.size
        first = last = None
        with open(self.folder / "tap.bin.tx", "rb") as f:
            while data := f.read(4096 * size):
                for ns, _, kind, keyed in rb_tap.RECORD_TX.iter_unpack(data[:len(data) - len(data) % size]):
                    if keyed and kind == rb_tap.DATA:
                        first = first or ns
                        if ns > first + (SKIP_S + HEARD_S) * 1e9:
                            break
                        last = ns
                else:
                    continue
                break
        if first is None:
            raise ValueError("no keyed packet in the recording")
        begin = first + int(SKIP_S * 1e9)
        path = self.folder / "tap.bin"
        with open(path, "rb") as f:
            low, high = 0, os.path.getsize(path) // rb_tap.RECORD
            total = high
            while low < high:                    # the times of arrival only go up
                middle = (low + high) // 2
                f.seek(middle * rb_tap.RECORD)
                if int.from_bytes(f.read(8), "little") < begin:
                    low = middle + 1
                else:
                    high = middle
            f.seek(low * rb_tap.RECORD)
            dtype = np.dtype([("ns", "<u8"), ("p", "u1", rb_tap.SIZE)])
            count = min(total - low, int(HEARD_S * RATE / rb_tap.PACKET))
            block = np.frombuffer(f.read(count * rb_tap.RECORD), dtype)
        return rb_tap.decode(block["p"][block["ns"] <= last])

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
        if not a.tone_shot:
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
        stem = "tone-shot" if a.tone_shot else re.sub(r"[^A-Za-z0-9_-]", "-", a.file.stem)[:40]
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
            if not a.tone_shot:                  # the tap ends even if this program dies
                self.start_tap(math.ceil(self.longest * (1 + CHECK_SHARE) + START_S + 60))
            try:
                self.play()
            finally:
                if self.player:                  # before anything else is waited for
                    self.run.update(player_exit=self.player.returncode, cutoff=self.report and self.report.get("cutoff"),
                                    player_result=self.report and self.report.get("result"))
                    if self.cut_code is None and self.must_cut():      # play() did not come that far
                        self.cut_now()
            if self.tap:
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
            keyed, heard = None, True
            if a.rehearse:
                self.run["keyed_check"] = "skipped: the simulated radio's signal does not change with the key"
            else:
                keyed = self.keyed_level()
                heard = keyed is not None and keyed - before >= HEARD_DB
                self.run["keyed_check"] = "heard" if heard else "NOT HEARD"
            self.run["level_keyed_dbfs"] = keyed
            code, result = self.judge(after, back, heard, keyed, before)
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
        elif self.run["timer"] == "not known":
            say("It is not known whether the cut timer was taken away. THE RADIO MAY STILL BE KEYED if the player did not "
                "unkey: if in doubt, SWITCH OFF ITS POWER")
        self.run.update(result=result, exit_code=code, ended=now())
        self.save()
        say(f"{'REHEARSAL, nothing was transmitted. ' if a.rehearse else ''}{result}. Files: {self.folder}")
        lock.close()
        return code

    def judge(self, after, back, heard, keyed, before):
        """(exit code, result) after the end checks. Takes the timer away only if all of them passed."""
        player_code, cut_ok = self.run["player_exit"], self.cut_code == 0 or self.cutoff_cut()
        sent = f"sent with underruns (the player ended with exit code {player_code})" if player_code == 6 else "ok"
        if not back and not (cut_ok and after is None):          # a cut FPGA gives no level
            self.cut_now()
            return 5, "the level did not come back: THE RADIO MAY STILL BE KEYED"
        if self.signum:
            return 1, f"interrupted by {signal.Signals(self.signum).name}"
        clean = player_code in (0, 6) and self.report and self.report.get("cutoff") == "not needed"
        if self.cut_code is not None or not clean or "stopped" in self.run:
            result = f"the player ended with exit code {player_code}, cutoff {self.run['cutoff']}"
            if "stopped" in self.run:
                result += f", stopped because: {self.run['stopped']}"
            if self.cut_code is not None:
                result += "; the FPGA was cut at once" if cut_ok else \
                    "; THE CUT COMMAND FAILED: THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER"
            return 3, result
        if not heard:
            level = "it could not be measured" if keyed is None else f"{keyed} dBFS, {before} before"
            return 3, (f"{sent}, but the receiver did not hear the transmission (level while keyed: {level}), so the end "
                       "check proves nothing" + ("; the tap failed: see tap.log" if "tap_died" in self.run else ""))
        self.run["timer"] = "not known"          # until it is certain that it is gone
        self.timer.cancel()
        self.run["timer"] = "cancelled"
        result = f"{sent}: no carrier heard after the end"
        if "tap_died" in self.run or self.run.get("tap_exit"):
            return 3, f"{result}, but the tap failed: see tap.log"
        if "monitor_died" in self.run:
            result += "; the monitor died"
        return 0, result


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
    p.add_argument("file", type=Path, nargs="?", help="WAV to send")
    p.add_argument("--tone-shot", action="store_true", help="no file: a tone of 1233 Hz for 5 s with rb_tx_load.py")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--tx-freq", type=int, required=True, help="Hz")
    p.add_argument("--dummy-load-confirmed", action="store_true", help="passed on to the player: load on RF-OUT, no antenna")
    p.add_argument("--rx-gain", type=int, help="-12 to 48 dB; required for a real run (a rehearsal: -12)")
    p.add_argument("--rehearse", action="store_true", help="simulated radio; the cut command and the timer do nothing")
    a = p.parse_args(argv)
    if not a.rehearse and not a.dummy_load_confirmed:
        p.error("--dummy-load-confirmed is required")
    if bool(a.file) == a.tone_shot:
        p.error("give a FILE, or --tone-shot without one")
    if a.rx_gain is None:
        if not a.rehearse:
            p.error("--rx-gain is required for a real run")
        a.rx_gain = -12
    if not -12 <= a.rx_gain <= 48:
        p.error("--rx-gain must be -12 to 48")
    if not 1_800_000 <= a.tx_freq <= 30_000_000:
        p.error("--tx-freq must be 1.8 to 30 MHz")
    a.file, a.out_dir = a.file and a.file.resolve(), a.out_dir.resolve()
    trial = Trial(a)
    try:
        return trial.go()
    except (Refused, Fault, OSError) as e:
        if not trial.player:
            say(f"REFUSED: {e}")
            return 2
        say(f"FAULT after the player was started: {e}. The cut timer: {trial.run['timer']}. If in doubt whether the radio "
            "is keyed, SWITCH OFF ITS POWER")
        return 3
    finally:
        rb_tx_load.wait_told(5)


if __name__ == "__main__":
    sys.exit(main())
