#!/usr/bin/env python3
"""Send one modem hour after another while the radio records itself. Each hour is one run of self_record.py, with its own
timer that resets the FPGA. docs/SELF_SERIES.md.

    self_series.py SET --out-dir DIR --tx-freq HZ --rx-gain G --plan                                what is done and what is left
    self_series.py SET --out-dir DIR --tx-freq HZ --rx-gain G --dummy-load-confirmed --rehearse     a simulated radio
    self_series.py SET --out-dir DIR --tx-freq HZ --rx-gain G --dummy-load-confirmed --transmit --expected-dbfs DBFS
                                                                                                    THE REAL RADIO

    self_series.py status DIR        what is done, what runs, when it ends, what is left
    self_series.py pause DIR         finish this hour, then wait
    self_series.py stop DIR          finish this hour, then end
    self_series.py resume DIR        take back pause and stop; after a fault: add --after-fault

DIR is the memory. The same command goes on after any stop. DIR holds:
    self-UTC-MODE/            one hour, as self_record.py leaves it
    receipt/NAME.json         from series_keeper.py: the hour is in the store and was looked at. No next hour without it
    counted/NAME.json         this hour counts; its tap.bin was then deleted here
    not-counted/NAME.json     this hour does not count, and why
    decoded/NAME.json         from series_keeper.py: what the decoder said
    STOP, PAUSE               see above. Any fault makes STOP, with the reason in it
    series.json, now.json, boot.json, self_record.log

Exit codes: 0 all sent, 1 interrupted, 2 refused before anything was sent, 3 stopped: see DIR/STOP.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import hours_run  # noqa: E402
import rb_play  # noqa: E402
import rb_tap  # noqa: E402
import self_record  # noqa: E402
from bench_run import Interrupted, Refused, say  # noqa: E402

CHILD = [sys.executable, str(HERE / "self_record.py")]
RX = HERE / "rb_rx.py"
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
LOCK = "~/.self_series.lock"                # one series on the real radio, whatever its folder
POLL_S = 3.0
RECEIVE_S = 60                              # receive only, at every start
RATE_OK = 47900, 48100                      # samples per second in it
LEVEL_DB = 6                                # as docs/SELF_RECORD.md
SPARE_BYTES = 5e9
TAP_BYTES = (rb_tap.RECORD + rb_tap.RECORD_TX.size) * 48000 / rb_tap.PACKET         # per second
STREAK = 18                                 # clean hours in a row that are needed: docs/SELF_RECORD.md
# How long an hour takes besides the key and the rest, measured in run 4 (the WAV's SHA-256 is an estimate):
CHECK_SHARE = 0.0161                        # the player's check of the file, of its length
AROUND_S = 14 + 11                          # self_record.py before the check, and after the end
SHA_S = 10
CHILD_STOP_S = 200                          # self_record.py's own limits after SIGTERM add up to about 160 s
ENDED_BY_SIGNAL = 1, -signal.SIGTERM         # self_record.py's own code, and that of a Python that was still starting
BY_HAND = "by hand"


class Halt(Exception):
    """STOP is there."""


class Fault(Exception):
    """Makes STOP."""


# ---- files ----

def put(path, text):
    """Whole or not at all, as rb_play.write_json()."""
    with open(f"{path}.tmp", "w") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    os.replace(f"{path}.tmp", path)


def read(path):
    """The JSON object in a file, or None: not there, half written, or something else."""
    try:
        found = json.loads(path.read_text())
        return found if isinstance(found, dict) else None
    except (OSError, ValueError):
        return None


def utc():
    return self_record.now()


def stop_text(out_dir):
    """What STOP says, or None if there is no STOP."""
    try:
        return (out_dir / "STOP").read_text(errors="replace").strip() or f"{BY_HAND} (the file is empty)"
    except FileNotFoundError:
        return None


def write_stop(out_dir, why):
    """An earlier reason is kept."""
    before = stop_text(out_dir)
    put(out_dir / "STOP", f"{before}\n{why}\n" if before else f"{why}\n")


# ---- what is on the disk ----

class Hour:
    """One folder. kind: 'unfinished' (run.json has no end), 'interrupted' (by a person), 'ended' (to be judged, or waits for
    its receipt), 'counted', 'not counted'."""

    def __init__(self, folder):
        self.folder, self.name, self.why = folder, folder.name, None
        out_dir = folder.parent
        self.run = read(folder / "run.json") or {}
        self.mode = Path(self.run.get("file") or f"{self.name.split('-', 2)[-1]}.wav").stem
        self.tap = folder / "tap.bin"
        self.decoded = read(out_dir / "decoded" / f"{self.name}.json")
        self.count = read(out_dir / "counted" / f"{self.name}.json")
        refused = read(out_dir / "not-counted" / f"{self.name}.json")
        if refused:
            self.kind, self.why = "not counted", refused.get("why")
        elif self.decoded and self.decoded.get("exact") is False:
            self.kind, self.why = "not counted", f"decoded, not exact: {self.decoded.get('line')}"
        elif self.count:
            self.kind = "counted"
        elif "ended" not in self.run:
            self.kind = "unfinished"
        else:
            self.kind = "interrupted" if self.run.get("exit_code") == 1 else "ended"


def hours(out_dir):
    """All hours in the order of time. The tone shots are not among them."""
    return [Hour(f) for f in sorted(out_dir.glob("self-*")) if f.is_dir() and not f.name.endswith("-tone-shot")]


def streak(found):
    """Clean hours in a row up to now. An hour that a person or a crash cut short says nothing, so it is left out."""
    n = 0
    for h in found:
        n = n + 1 if h.kind == "counted" else 0 if h.kind == "not counted" else n
    return n


def flaw(hour, sha256, tone_dbfs):
    """Why this hour is not good, or None. Everything comes from the files that the hour left."""
    run, tap = hour.run, read(hour.folder / "tap.bin.json")
    logs = [read(f) for f in hour.folder.glob("rb_play_*.json")]
    if len(logs) != 1 or not logs[0] or not tap:
        return "the player's log or tap.bin.json is missing or cannot be read"
    player = logs[0]
    for what, found, good in (
            ("exit code of self_record.py", run.get("exit_code"), 0),
            ("exit code of the player", run.get("player_exit"), 0),
            ("result of the player", run.get("player_result"), "ok"),
            ("cut timer", run.get("timer"), "cancelled"),
            ("level back after the end", run.get("level_back"), True),
            ("exit code of the tap", run.get("tap_exit"), 0),
            ("cutoff", player.get("cutoff"), "not needed"),
            ("underruns", player.get("underruns"), 0),
            ("receive samples lost without a gap", player.get("silent_loss_samples"), 0),
            ("sequence gaps in the player", player.get("sequence_gaps"), 0),
            ("packets missing in the player", player.get("missing_packets"), 0),
            ("SHA-256 of the file that was sent", player.get("sha256"), sha256),
            ("result of the tap", tap.get("result"), "ok"),
            ("sequence gaps in the tap", tap.get("sequence_gaps"), 0),
            ("packets missing in the tap", tap.get("missing_packets"), 0),
            ("packets dropped in the tap's queue", tap.get("dropped_in_queue"), 0),
            ("packets dropped by the kernel", tap.get("kernel_drops"), 0)):
        if found != good:
            return f"{what}: {found}, not {good}"
    if run.get("rehearse"):                 # the simulated radio's signal does not change with the key
        return None
    if run.get("keyed_check") != "heard":
        return f"the transmission was not heard: {run.get('keyed_check')}"
    return level_flaw(run.get("level_keyed_dbfs"), player, tone_dbfs)


def shot_flaw(level, expected):
    """Every tone shot, the first one too, against the level that a person gave."""
    if not isinstance(level, (int, float)):
        return "the tone shot has no level"
    if not abs(level - expected) <= LEVEL_DB:
        return f"the tone shot was received at {level} dBFS, more than {LEVEL_DB} dB from the {expected} given with --expected-dbfs"


def level_flaw(found, player, tone_dbfs):
    """The player gives every file the same peak as the tone shot. A tone's mean is its peak; a modem signal's mean is lower
    by the crest factor, which the player's check of the file has measured. So each mode has its own expected level. In run 4
    this came within 0.1 dB, and in all 99 signals the 2 s that are measured are within 0.6 dB of the whole file."""
    try:
        expected = tone_dbfs + 20 * math.log10(player["file_rms"] / player["file_peak"])
        if abs(found - expected) <= LEVEL_DB:
            return None
        return f"level while keyed: {found} dBFS, more than {LEVEL_DB} dB from the {expected:.1f} expected from the tone shot"
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as e:
        return f"the level while keyed cannot be compared: {e!r}"


def seconds_each(key_s):
    return key_s / rb_play.MAX_DUTY + CHECK_SHARE * key_s + AROUND_S + SHA_S


def about(seconds):
    return f"{seconds / 3600:.1f} h" if seconds >= 3600 else f"{seconds / 60:.0f} min"


# ---- the series ----

class Series:
    def __init__(self, a, rows, sha256):
        self.a, self.dir, self.rows, self.signum, self.doing_now = a, a.out_dir, rows, None, None
        self.sha256 = sha256                    # {mode: that of its WAV} of the whole set
        self.how = "rehearse" if a.rehearse else "transmit"
        self.expected = None if a.rehearse else a.expected_dbfs     # of a tone shot, given by a person. Nothing here changes it

    # ---- waiting: every wait goes through look() ----

    def look(self):
        """A signal or STOP ends the series here."""
        if self.signum:
            raise Interrupted(signal.Signals(self.signum).name)
        if (text := stop_text(self.dir)) is not None:
            raise Halt(text)

    def wait(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.look()
            time.sleep(min(left, POLL_S, 1.0))

    def gate(self):
        """STOP ends the series; PAUSE holds it here. There is no radio, player or timer while it waits."""
        while True:
            self.look()
            if not (self.dir / "PAUSE").exists():
                return
            self.doing("paused")
            time.sleep(POLL_S)

    def doing(self, what, mode=None, seconds=None):
        """now.json: for status and for the keeper, which stays away from this computer until 'until'."""
        if (what, mode) != self.doing_now:
            self.doing_now = what, mode
            say(f"{mode}: {what}" if mode else what)
            rb_play.write_json(str(self.dir / "now.json"), {"doing": what, "mode": mode, "since": utc(),
                                                            "until": None if seconds is None else time.time() + seconds})

    # ---- before anything ----

    def alone(self):
        """Refuse if anything of an earlier start still runs or is armed. It may key the radio, or cut it in the middle of ours."""
        self.lock = open(self.dir / ".self_series.lock", "a")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another self_series.py works in this folder") from None
        if not self.a.rehearse:
            self.radio_lock = open(os.path.expanduser(LOCK), "a")
            try:
                fcntl.flock(self.radio_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Refused("another self_series.py --transmit runs, in another folder") from None
        with open(os.path.expanduser(self_record.LOCK), "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)        # let go again at the end of this block
            except BlockingIOError:
                raise Refused("a self_record.py of an earlier start still runs. It ends its hour by itself. Wait for it") from None
        r = subprocess.run(["systemctl", "list-units", "--type=timer", "--state=active", "--no-legend", "--plain", "self-*"],
                           capture_output=True, text=True, timeout=20)
        if r.returncode:
            raise Refused(f"the list of timers is not known: {r.stderr.strip()}")
        if timers := [line.split()[0] for line in r.stdout.splitlines() if line.strip()]:
            raise Refused(f"a cut timer of an earlier hour is armed: {', '.join(timers)}. Wait until it has acted. It resets the "
                          "FPGA, so restart the Pi after it")
        if not self.a.rehearse:
            self_record.check_station()

    def same_as_before(self):
        """One folder holds one series: the levels and the counts in it must be comparable."""
        mine = {"how": self.how, "tx_freq": self.a.tx_freq, "rx_gain": self.a.rx_gain, "expected_dbfs": self.expected}
        before = read(self.dir / "series.json")
        if before and (other := {k: before.get(k) for k, v in mine.items() if before.get(k) != v}):
            raise Refused(f"this folder was begun with other options: {other}. Use another --out-dir")
        boot, last = BOOT_ID.read_text().strip(), read(self.dir / "boot.json")
        if (last or {}).get("boot_id") != boot and not self.a.rehearse and not self.a.restarted_ok:
            raise Refused(("the Pi was restarted since the last start, so power was lost and the bench may have changed" if last else
                           "this folder does not say when the Pi was last started") +
                          ". Look at the load on RF-OUT, then add --restarted-ok")
        rb_play.write_json(str(self.dir / "boot.json"), {"boot_id": boot, "utc": utc()})
        rb_play.write_json(str(self.dir / "series.json"), {**mine, "modes": [[r["mode"], r["key_s"]] for r in self.rows]})
        for name in ("receipt", "counted", "not-counted", "decoded"):
            (self.dir / name).mkdir(exist_ok=True)

    # ---- the start procedure of docs/SELF_RECORD.md ----

    def begin(self):
        self.rest("tone shot")                  # now, because self_record.py would wait for it in the tone shot's own time
        self.gate()
        self.doing("receive only", seconds=RECEIVE_S + 60)
        self.receive_only()
        self.gate()
        self.doing("tone shot", seconds=60)
        self.tone_shot()

    def receive_only(self):
        """60 s without the key: the samples change, no gap, the right rate."""
        out, air = self.dir / "start.iq", None
        if self.a.rehearse:
            air = self_record.simulated_radio()
        port = air.port if air else self_record.REAL_PORT
        try:
            with open(self.dir / "start.log", "w") as log:
                p = subprocess.Popen([sys.executable, str(RX), "--freq", str(self.a.tx_freq), "--gain", str(self.a.rx_gain),
                                      "--seconds", str(RECEIVE_S), "--out", str(out), "--port", str(port)],
                                     stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            try:
                end = time.monotonic() + RECEIVE_S + 30
                while p.poll() is None and time.monotonic() < end:
                    self.look()
                    time.sleep(0.1)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait()
        finally:
            if air:
                air.quit = True
            out.unlink(missing_ok=True)
        r = read(self.dir / "start.iq.json") or {}
        rate = r.get("measured_rate") or 0
        if p.returncode or r.get("samples_at_end") != "changing" or r.get("sequence_gaps") != 0 or r.get("missing_packets") != 0 \
                or not RATE_OK[0] <= rate <= RATE_OK[1]:
            raise Fault(f"receive only did not pass (exit code {p.returncode}, {r.get('sequence_gaps')} gaps, {rate} samples per "
                        "second): see start.log. Nothing was keyed")
        say(f"receive only: passed, {rate} samples per second")

    def tone_shot(self):
        code, folder = self.child(["--tone-shot"], 300)
        if self.signum and code in (0, *ENDED_BY_SIGNAL):
            raise Interrupted(signal.Signals(self.signum).name)
        run = read(folder / "run.json") if folder else None
        if code or not run or run.get("timer") != "cancelled":
            raise Fault(f"the tone shot failed (exit code {code}): {self.last_line()}")
        if self.a.rehearse:
            return say("tone shot: done. Its level means nothing in a rehearsal")
        level = run.get("level_keyed_dbfs")
        if why := shot_flaw(level, self.expected):
            raise Fault(why)
        say(f"tone shot: {level} dBFS while keyed, expected {self.expected}")

    # ---- hours that have ended ----

    def settle(self):
        """Judge every hour that has ended, wait for its receipt, then count it. Nothing is sent before this is through."""
        for hour in hours(self.dir):
            self.look()
            if hour.kind == "ended":
                if why := flaw(hour, self.sha256.get(hour.mode, "in the set"), self.expected):
                    self.not_counted(hour, why)
                receipt = self.wait_for_receipt(hour)
                hour.count = {"mode": hour.mode, "sha256": receipt["sha256"], "utc": utc()}
                rb_play.write_json(str(self.dir / "counted" / f"{hour.name}.json"), hour.count)
                hour.kind = "counted"
                say(f"{hour.name} counts")
            if hour.kind == "counted" and hour.tap.exists():        # also after a crash between the two
                hour.tap.unlink()                                   # only this file: tap.bin.tx and the logs stay
                say(f"{hour.name}: tap.bin deleted here, it is in the store")

    def not_counted(self, hour, why):
        rb_play.write_json(str(self.dir / "not-counted" / f"{hour.name}.json"), {"why": why, "utc": utc()})
        raise Fault(f"{hour.name} does not count: {why}")

    def wait_for_receipt(self, hour):
        """The receipt, which must hold the SHA-256 of this hour's own tap.bin and the verdict 'clean'."""
        path = self.dir / "receipt" / f"{hour.name}.json"
        mine = (read(hour.folder / "tap.bin.json") or {}).get("sha256")
        end = time.monotonic() + self.a.receipt_hours * 3600
        while (receipt := read(path)) is None:
            self.doing("waiting for the receipt", hour.name)
            if time.monotonic() > end:
                raise Fault(f"no receipt for {hour.name} after {self.a.receipt_hours} hours" +
                            (": the file is there, but cannot be read" if path.exists() else ": is series_keeper.py running?"))
            self.wait(POLL_S)
        if not mine or receipt.get("sha256") != mine:
            raise Fault(f"the receipt of {hour.name} has another SHA-256 than its tap.bin.json. Delete the receipt to get a new one")
        if receipt.get("verdict") != "clean":
            self.not_counted(hour, f"the store's verdict: {receipt.get('verdict')}")
        return receipt

    # ---- one hour ----

    def room(self, row):
        need, free = TAP_BYTES * (row["key_s"] + 20) + SPARE_BYTES, shutil.disk_usage(self.dir).free
        if free < need:
            raise Fault(f"{free / 1e9:.1f} GB free, but the next hour needs {need / 1e9:.1f}. See --plan for files that can go")

    def rest(self, before):
        """The player's rest. self_record.py would wait too, but would not see PAUSE and STOP."""
        if self.a.rehearse:
            return                              # its rest is kept in the folder of each hour
        try:
            r = rb_play.Rest(str(Path("~/.rb_play_rest.json").expanduser()), rb_play.MAX_DUTY)
            left = r.seconds_left()
            r.f.close()
        except rb_play.RadioError as e:
            raise Fault(str(e)) from e
        if left:
            self.doing(f"resting {left:.0f} s before it", before)
        self.wait(left)

    def send(self, row):
        """One run of self_record.py. The files that it leaves say whether the hour is good."""
        usual = row["key_s"] * (1 + CHECK_SHARE) + AROUND_S
        self.doing("sending", row["mode"], usual)
        code, folder = self.child([str(row["path"])], row["longest_s"] * (1 + self_record.CHECK_SHARE) + 600)
        if self.signum and code == -signal.SIGTERM:
            raise Interrupted(f"{signal.Signals(self.signum).name}, before self_record.py had begun")
        if folder is None:
            raise Fault(f"{row['mode']}: self_record.py ended with exit code {code} and sent nothing: {self.last_line()}")
        hour = Hour(folder)
        if hour.kind == "interrupted":
            say(f"{hour.name} was interrupted and does not count. Its cut timer: {hour.run.get('timer')}. If it is armed, it resets "
                "the FPGA: restart the Pi after that")
            raise Interrupted(signal.Signals(self.signum).name if self.signum else "a signal to self_record.py")
        if code or hour.kind != "ended":
            self.not_counted(hour, f"self_record.py ended with exit code {code}: {hour.run.get('result') or self.last_line()}")
        if why := flaw(hour, row["sha256"], self.expected):
            self.not_counted(hour, why)
        say(f"{hour.name}: good")

    def child(self, what, seconds):
        """Run self_record.py to its end: (exit code, its folder or None). It is in a session of its own, so neither Ctrl-C nor
        a lost terminal reaches it past this program. If this program is killed, it goes on: it ends the hour, unkeys, does its
        checks, and only then takes the timer away. A signal to this program is passed on once; then self_record.py unkeys and
        ends with its own checks, and this program waits for that."""
        before, path = set(self.dir.glob("self-*")), self.dir / "self_record.log"
        command = [*CHILD, *what, "--out-dir", str(self.dir), "--tx-freq", str(self.a.tx_freq), "--rx-gain", str(self.a.rx_gain),
                   "--dummy-load-confirmed", *(["--rehearse"] if self.a.rehearse else [])]
        with open(path, "ab") as log, open(path, "rb") as shown:
            shown.seek(0, os.SEEK_END)
            p = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            end, passed_on = time.monotonic() + seconds, False
            while p.poll() is None:
                if (self.signum or time.monotonic() > end) and not passed_on:
                    say("ending self_record.py: it unkeys and checks")
                    p.send_signal(signal.SIGTERM)
                    passed_on, end = True, time.monotonic() + CHILD_STOP_S
                elif time.monotonic() > end:
                    raise Fault(f"self_record.py (process {p.pid}) did not end. Its cut timer resets the FPGA. If in doubt whether "
                                "the radio is keyed, SWITCH OFF ITS POWER")
                self.show(shown)
                time.sleep(0.1)
            self.show(shown)
        new = [f for f in self.dir.glob("self-*") if f not in before]
        return p.returncode, new[0] if new else None

    @staticmethod
    def show(log):
        if data := log.read():
            with contextlib.suppress(OSError, ValueError):           # a lost terminal must not end the hour
                print(data.decode(errors="replace"), end="", flush=True)

    def last_line(self):
        try:
            return (self.dir / "self_record.log").read_text(errors="replace").splitlines()[-1]
        except (OSError, IndexError):
            return "it said nothing"

    # ---- all of it ----

    def go(self):
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, _: setattr(self, "signum", n))
        self.dir.mkdir(parents=True, exist_ok=True)
        self.alone()
        if (text := stop_text(self.dir)) is not None:
            say(f"STOP is there: {text}")
            say(f"To go on after the cause is found: self_series.py resume {self.dir}, then the same command.")
            return 3
        self.same_as_before()
        try:
            self.series()
        except Interrupted as e:
            say(f"INTERRUPTED by {e}. The same command goes on.")
            return 1
        except Halt as e:
            say(f"STOPPED: {e}")
            return 3
        except (Fault, Refused, bench_run.Fault, OSError, subprocess.SubprocessError) as e:
            why = f"{utc()} {e or type(e).__name__}"
            say(f"STOPPED: {why}")
            try:
                write_stop(self.dir, why)
            except OSError as error:                  # a full disk: the next start finds the same fault
                say(f"STOP could not be written: {error}")
            return 3
        finally:
            with contextlib.suppress(OSError):
                self.doing("ended")
        say(f"{'REHEARSAL, nothing was transmitted. ' if self.a.rehearse else ''}All {len(self.rows)} modes are done.")
        return 0

    def left(self):
        done = {h.mode for h in hours(self.dir) if h.kind == "counted"}
        return [r for r in self.rows if r["mode"] not in done]

    def series(self):
        self.settle()
        if not self.left():
            return
        self.gate()
        self.begin()
        while left := self.left():
            row = left[0]
            self.gate()
            self.room(row)
            bench_run.check_file(row, self.a.set / row["file"])      # its SHA-256, and longest_s
            self.rest(row["mode"])
            self.gate()                         # directly before the child starts
            self.send(row)
            self.settle()


# ---- for a person ----

def show_hours(out_dir, modes):
    """The part that --plan and status share. modes: [(mode, key_s)] of the series. Returns those that are left."""
    found = hours(out_dir)
    counted = [h for h in found if h.kind == "counted"]
    done = {h.mode for h in counted}
    exact = sum(bool(h.decoded and h.decoded.get("exact")) for h in counted)
    left = [(m, s) for m, s in modes if m not in done]
    say(f"{len(counted)} hours count, {exact} of them decoded exactly: {' '.join(h.mode for h in counted) or '-'}")
    say(f"clean hours in a row: {streak(found)} of the {STREAK} that are needed")
    if left:
        say(f"{len(left)} modes left, about {about(sum(seconds_each(s) for _, s in left))}: {' '.join(m for m, _ in left)}")
    for h in found:
        if h.kind == "unfinished" and h is found[-1] and running():
            say(f"{h.name}: runs now")
        elif h.kind == "unfinished":
            say(f"WARNING: {h.name}: run.json is unfinished or damaged. This hour was NOT EXAMINED FOR A LOSS and is in no count. "
                "Its files are kept: look at them")
        elif h.kind in ("interrupted", "not counted"):
            say(f"{h.name}: {h.kind}{f', {h.why}' if h.why else ''}")
    return left


def plan(a, rows):
    left = show_hours(a.out_dir, [(r["mode"], r["key_s"]) for r in rows])
    if left:
        keyed = sum(s for _, s in left)
        say(f"keyed {about(keyed)} of it, {100 * keyed / sum(seconds_each(s) for _, s in left):.0f} %. Longer if a receipt takes "
            "longer than the rest")
        say(f"an hour needs {(TAP_BYTES * max(s for _, s in left) + SPARE_BYTES) / 1e9:.1f} GB free here, "
            f"{shutil.disk_usage(existing(a.out_dir)).free / 1e9:.1f} GB are")
    kept = [h for h in hours(a.out_dir) if h.kind in ("unfinished", "interrupted", "not counted") and h.tap.exists()]
    if kept:
        say("recordings of hours that do not count. Nothing deletes them but you, when nobody needs them any more:")
        for h in kept:
            say(f"    rm {h.tap}      # {h.tap.stat().st_size / 1e9:.2f} GB{', RUNS NOW' if running() and h is kept[-1] else ''}")


def existing(path):
    return path if path.exists() else existing(path.parent)


def running(path=None):
    """Is the lock of self_record.py (or this one) held?"""
    try:
        with open(path or os.path.expanduser(self_record.LOCK)) as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except FileNotFoundError:
        return False
    except BlockingIOError:
        return True


def status(out_dir):
    series, now = read(out_dir / "series.json"), read(out_dir / "now.json") or {}
    if not series:
        say(f"no series was started in {out_dir}")
        return 2
    show_hours(out_dir, series["modes"])
    if running(out_dir / ".self_series.lock"):
        text = f"runs: {now.get('doing')} {now.get('mode') or ''}, since {now.get('since')}"
        if now.get("until"):
            text += f", until about {datetime.datetime.fromtimestamp(now['until'], datetime.timezone.utc):%H:%M} UTC"
        say(text)
    else:
        say("the series program does not run" + (", BUT AN HOUR OF IT STILL DOES" if running() else ""))
    if (out_dir / "PAUSE").exists():
        say("PAUSE is there: it waits after this hour")
    if (text := stop_text(out_dir)) is not None:
        say(f"STOP is there: {text}")
    return 0


def person(argv):
    """pause, resume, stop, status"""
    p = argparse.ArgumentParser(prog=f"self_series.py {argv[0]}", allow_abbrev=False)
    p.add_argument("dir", type=Path)
    if argv[0] == "resume":
        p.add_argument("--after-fault", action="store_true", help="also take away a STOP that a fault made")
    a = p.parse_args(argv[1:])
    if not a.dir.is_dir():
        p.error(f"{a.dir} is not a folder")
    if argv[0] == "status":
        return status(a.dir)
    if argv[0] == "pause":
        put(a.dir / "PAUSE", f"{BY_HAND} {utc()}\n")
        say("it waits after this hour. To go on: resume")
    elif argv[0] == "stop":
        write_stop(a.dir, f"{BY_HAND} {utc()}")
        say("it ends after this hour. To go on: resume, then the same command as before")
    else:
        text = stop_text(a.dir)
        if text and not a.after_fault and not all(line.startswith(BY_HAND) for line in text.splitlines()):
            say(f"STOP was made by a fault: {text}")
            say("Nothing was changed. When the cause is found: resume with --after-fault")
            return 2
        (a.dir / "PAUSE").unlink(missing_ok=True)
        (a.dir / "STOP").unlink(missing_ok=True)
        say("PAUSE and STOP are gone." + ("" if running(a.dir / ".self_series.lock") else
                                          " The series program does not run: give the same command as before"))
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] and argv[0] in ("pause", "resume", "stop", "status"):
        return person(argv)
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    p.add_argument("set", type=Path, help="folder with MODE.wav and MODE.json of each mode, as for hours_run.py")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--plan", action="store_true", help="only show what is done and what is left")
    how.add_argument("--rehearse", action="store_true", help="simulated radio; the cut command and the timer do nothing")
    how.add_argument("--transmit", action="store_true", help="the real radio")
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--tx-freq", type=int, required=True, help="Hz")
    p.add_argument("--rx-gain", type=int, required=True, help="-12 to 48 dB, as chosen in the trial")
    p.add_argument("--expected-dbfs", type=float, metavar="DBFS", help="with --transmit: the level of a good tone shot at this gain, "
                   f"from the trial. A tone shot more than {LEVEL_DB} dB from it stops the series")
    p.add_argument("--dummy-load-confirmed", action="store_true", help="passed on: load on RF-OUT, no antenna, no amplifier")
    p.add_argument("--modes", help="only these, separated by commas")
    p.add_argument("--skip-modes", help="not these, for example those that are recorded already")
    p.add_argument("--receipt-hours", type=float, default=4, help="stop if an hour has no receipt after this time (default 4)")
    p.add_argument("--restarted-ok", action="store_true", help="somebody has looked at the bench since the Pi was last started")
    a = p.parse_args(argv)
    if not a.plan and not a.dummy_load_confirmed:
        p.error("--dummy-load-confirmed is required")
    if a.transmit and not (a.expected_dbfs is not None and -200 < a.expected_dbfs < 0):
        p.error("--transmit needs --expected-dbfs, the level of a good tone shot, for example from the trial")
    a.set, a.out_dir = a.set.resolve(), a.out_dir.resolve()
    try:
        every = hours_run.read_set(a.set)
        named = {r["mode"] for r in every}
        only, skip = (set(x.split(",")) if x else set() for x in (a.modes, a.skip_modes))
        if unknown := (only | skip) - named:
            raise Refused(f"not in the set: {', '.join(sorted(unknown))}")
        rows = [r for r in every if r["mode"] not in skip and (not only or r["mode"] in only)]
        if not rows:
            raise Refused("no mode is left to send")
        for r in rows:
            if (longest := rb_play.limits(r["key_s"])[1]) > rb_play.KEY_CEILING:
                raise Refused(f"{r['mode']} could stay keyed {longest:.0f} s, more than {rb_play.KEY_CEILING:.0f}")
        if a.plan:
            plan(a, rows)
            return 0
        return Series(a, rows, {r["mode"]: r["sha256"] for r in every}).go()
    except (Refused, bench_run.Fault, OSError, subprocess.SubprocessError) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
