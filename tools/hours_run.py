#!/usr/bin/env python3
"""Send one unbroken hour of data in each modem mode while an SDRplay records, and wait after each until the recording is
in the store. docs/HOURS_99.md.

    hours_run.py SET --plan [--out-dir DIR]                                         what is there and what is done; no radio
    hours_run.py SET --rehearse --dummy-load-confirmed --tx-freq HZ --out-dir DIR   a simulated radio; transmits nothing
    hours_run.py SET --transmit --dummy-load-confirmed --tx-freq HZ --out-dir DIR --transfer-state DIR     THE REAL RADIO
With the SDRplay on a second computer, add --recorder-host HOST --recorder-tools DIR --recorder-dir DIR. A rehearsal then
needs --real-receiver.

SET holds MODE.wav, MODE.bin and MODE.json for each mode that is to be sent. Each transmission has a folder
DIR/hours-UTC-MODE with the recording, sent.jsonl, the player's logs, recorder.log, the data (MODE.bin) and hour.json: the line
of the manifest. These folders are also the memory of the run: the same command goes on with the first mode that has no whole
hour yet. An hour with an underrun or with a gap in the recording does not count and is sent again, at most twice.

--transfer-state is the folder in which the program that feeds the store reports. After each hour this program waits for the
file sent/NAME in it, NAME being the name of the recording folder, and stops if there is a file refused/NAME.

Exit codes: 0 all sent, 1 interrupted, 2 refused before anything was sent, 3 stopped by a fault.
"""
import datetime
import fcntl
import json
import math
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bench_run  # noqa: E402
import rb_play  # noqa: E402
import rec_link  # noqa: E402
from bench_run import CUT, NO_CUT, QUIET_S, START_S, Fault, Interrupted, Refused, Timer, say  # noqa: E402

# A gap this near to the signal counts as inside it. The start of the signal is known to about 0.1 s (when the key acts), the time
# of a gap to about the recorder's block of 0.05 s. On a real Pi the gaps came 0.6 s after the end and 0.9 s before a start.
MARGIN_S = 0.2
REPEATS = 2
CHECK_SHARE = 0.25                  # the player reads the whole file before key-up: allow this share of its length
RECORD_BYTES = 48000 * (2 * 4 + 2)  # per second: I/Q in cs24_32, and audio
SPARE_BYTES = 3e9                   # the recorder itself stops below 2 GB
POLL_S = 1.0
CLOCK_S = 0.1                       # the clocks of two computers: most offset plus uncertainty at the start of an hour
CONNECT_S = 30                      # allowed for ssh before the recorder starts
STOP_S = 90                         # for the recorder host to end its recorder; it gives it 60 s to close the files
ON_RECORDER = ".on-recorder"        # in --out-dir: one file for each hour that may still be on the recorder host


# ---- what is on the disk ----

def read_set(folder, only=None):
    """The manifest lines of the files that are there, in the order of the 99 modes."""
    try:
        rows = sorted((json.loads(f.read_text()) for f in folder.glob("*.json")), key=lambda r: r["number"])
        for r in rows:
            if r["schema"] != "hour/1" or not (folder / r["file"]).is_file() or not re.fullmatch(r"\w+", r["mode"]):
                raise Refused(f"{r['mode']}: not a file of this test, or its WAV file is not there")
            source = rb_play.Source(str(folder / r["file"]))
            r["key_s"] = rb_play.planned_seconds(source)
            source.f.close()
    except (OSError, ValueError, KeyError, TypeError, rb_play.FileRefused) as e:
        raise Refused(f"cannot use the set: {e!r}") from e
    if missing := set(only or []) - {r["mode"] for r in rows}:
        raise Refused(f"not in the set: {', '.join(sorted(missing))}")
    rows = [r for r in rows if not only or r["mode"] in only]
    if not rows:
        raise Refused("the set is empty")
    return rows


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


def clocks(folder):
    """(the recorder's clock less the player's, how near a gap may come to the signal) for this hour. Without clock.json one
    computer did both."""
    path = folder / "clock.json"
    if not path.exists():
        return 0.0, MARGIN_S
    found = json.loads(path.read_text()).values()
    offsets = [c["offset_s"] for c in found]
    return (sum(offsets) / len(offsets),
            MARGIN_S + max(c["uncertainty_s"] for c in found) + (max(offsets) - min(offsets)) / 2)


def gap_inside(folder, line):
    """The first line of recorder.log about a gap inside this transmission, or None."""
    began = datetime.datetime.fromisoformat(line["start"]).timestamp()
    offset, margin = clocks(folder)
    for text in lines(folder / "recorder.log"):
        if "GAP at sample" in text:
            m = re.search(r"GAP at sample \d+, (\S+): (\d+|unknown length),", text)
            if not m:
                return text
            at = datetime.datetime.fromisoformat(m[1]).timestamp() - offset
            size = 0 if m[2].startswith("unknown") else int(m[2]) / 48000
            if at + size > began - margin and at < began + line["length_s"] + margin:
                return text
    return None


def flaw(folder, line):
    """Why this recording of a transmission does not count, or None."""
    reports = list(folder.glob("rx-*-run.json"))
    if not reports:
        return "the recorder wrote no report"
    if gap := gap_inside(folder, line):
        return gap
    if (folder / "clock.json").exists():
        # A recorder on a second computer can end early while the network hides that from the runner.
        report = json.loads(reports[0].read_text())
        first = datetime.datetime.fromisoformat(report["start_utc"]).timestamp() - clocks(folder)[0]
        began = datetime.datetime.fromisoformat(line["start"]).timestamp()
        if first > began or first + report["seconds"] < began + line["length_s"]:
            return "the recording does not cover the whole transmission"
    return None


def whole(folder):
    """Is a whole hour in this folder: sent without a break, recorded without a gap, and the recording closed?"""
    try:
        sent = [json.loads(x) for x in lines(folder / "sent.jsonl")]
        return len(sent) == 1 and not flaw(folder, sent[0])
    except (ValueError, KeyError, TypeError) as e:
        raise Fault(f"{folder.name}: what is in it cannot be read: {e!r}") from e


def hours(out_dir, how):
    """{mode: (folder, manifest line)} of the whole hours of this kind."""
    found = {}
    for path in sorted(out_dir.glob("hours-*/hour.json")) if out_dir else []:
        try:
            row = json.loads(path.read_text())
            if row["how"] == how and whole(path.parent):
                found[row["mode"]] = path.parent, row
        except (OSError, ValueError, KeyError) as e:
            raise Fault(f"{path} cannot be read: {e!r}") from e
    return found


# ---- one hour ----

class Hour(bench_run.Run):
    def __init__(self, a, row, test, clock=None):
        super().__init__(a, [row], "hours-{}-" + row["mode"])
        self.test, self.why, self.keyed = test, None, False
        self.unfetched, self.alive = None, 0
        if clock:
            rec_link.write(self.folder / "clock.json", {"before": clock})
        test.take_signals()
        shutil.copyfile(a.set / row["payload"], self.folder / row["payload"])
        rb_play.write_json(str(self.folder / "hour.json"),
                           {"how": test.how, **{k: v for k, v in row.items() if k not in ("path", "key_s", "longest_s")}})

    # With a recorder on a second computer: recorder_source and the rest of the run are the same.

    @property
    def marker(self):
        return self.a.out_dir / ON_RECORDER / self.name

    def look(self):
        super().look()
        if self.test.link and time.monotonic() - self.alive >= rec_link.ALIVE_S:
            self.alive = time.monotonic()
            self.recorder.stdin.write(b"alive\n")

    def start_recorder(self):
        if not self.test.link:
            return super().start_recorder()
        source, _ = self.recorder_source()
        self.marker.parent.mkdir(exist_ok=True)
        rec_link.write(self.marker, {"recorded": False})
        with open(self.folder / "recorder.log", "a") as log:
            self.recorder = self.test.link.record(
                self.name, [*source, "--rate", "48000", "--audio", "--audio-gain-db", str(self.a.audio_gain_db)], log)
        end = time.monotonic() + CONNECT_S + 30
        while "rec_host: WRITING" not in lines(self.folder / "recorder.log"):
            self.look()
            if time.monotonic() > end:
                raise Fault("the recorder writes nothing: see recorder.log")
            time.sleep(0.1)
        rec_link.write(self.marker, {"recorded": True})
        self.sleep(bench_run.QUIET_S)

    def end_recorder(self):
        if not self.test.link:
            return super().end_recorder()
        if not self.recorder:
            return
        try:
            self.recorder.stdin.write(b"stop\n")
            self.recorder.stdin.close()
        except OSError:
            pass                                    # the connection is gone: the recorder host ends the recorder by itself
        try:
            self.recorder.wait(STOP_S)
        except subprocess.TimeoutExpired:
            self.recorder.kill()
            self.recorder.wait()
        if s := self.test.stopped():                # a stop must be short: the next start fetches
            say(f"{self.name} stays on the recorder host; the same command fetches it")
            self.unfetched = Interrupted(s)
            return
        try:
            rec_link.fetch(self.test.link, self.folder, self.marker)
        except (Fault, Interrupted, OSError, ValueError, KeyError) as e:
            self.unfetched = e if isinstance(e, (Fault, Interrupted)) else Fault(f"{self.name} is not fetched: {e!r}")

    # The signals are those of the whole test.
    signum = property(lambda self: self.test.signum, lambda self, n: None)

    def arm(self, i, row):
        """For the time in which the player reads the file. It covers the transmission too, should watch() never act."""
        timer = Timer(f"{self.name}-check", NO_CUT if self.a.rehearse else CUT)
        timer.arm(math.ceil(row["longest_s"] * (1 + CHECK_SHARE) + START_S))
        return timer

    def watch(self, timer, row):
        """The player writes its log at the end of the check, about a second before key-up. Then a timer that ends soon after the
        transmission takes the place of the long one. There is always at least one."""
        if self.keyed or not any(self.folder.glob("rb_play_*.json")):
            return timer
        self.keyed = True
        short = Timer(f"{self.name}-key", timer.command)
        short.arm(math.ceil(row["longest_s"] + START_S))
        timer.cancel()
        return short

    def check_end(self, code, out):
        """Exit code 6 of rb_play.py means underruns and nothing else: a cutoff that acted gives 5, every other fault its own
        code. It also comes after the fourth underrun, when the player has unkeyed and ended early."""
        if code == 6:
            try:
                log = json.loads(out.splitlines()[-1])
                if (log["exit_code"], log["cutoff"]) == (6, "not needed") and log["unkey_utc"]:
                    self.why = f"{log['underruns']} underrun(s) in the player"
                    return
            except (IndexError, ValueError, KeyError, TypeError):
                pass
        super().check_end(code, out)

    def note(self, row, start, code):
        if self.why:
            self.not_counted(start.isoformat())
        else:
            super().note({**row, "seed": None, "bytes": None}, start, code)

    def not_counted(self, start):
        say(f"{self.rows[0]['mode']} DOES NOT COUNT: {self.why}")
        with open(self.folder / "not-counted.jsonl", "a") as f:
            f.write(json.dumps({"start": start, "why": self.why}) + "\n")

    def go_on(self, done):
        return "To go on after the cause is found: the same command."

    def go(self):
        code = super().go()
        if self.unfetched:
            raise self.unfetched
        for text in lines(self.folder / "recorder.log"):
            if "GAP at sample" in text:
                say(text)
        for path in self.folder.glob("rb_play_*.json"):
            log = json.loads(path.read_text())
            say(f"player: check of the file {log.get('scan_seconds')} s, lowest buffer {log.get('lowest_buffer_ms')} ms")
        if not code and not self.why and not whole(self.folder):
            line = json.loads(lines(self.folder / "sent.jsonl")[0])
            self.why = flaw(self.folder, line)
            self.not_counted(line["start"])
        return code


# ---- the whole test ----

class Test:
    def __init__(self, a, rows):
        self.a, self.rows, self.signum = a, rows, None
        self.how = "rehearse" if a.rehearse else "transmit"
        a.out_dir.mkdir(parents=True, exist_ok=True)
        self.lock = open(a.out_dir / ".hours_run.lock", "w")
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another hours_run.py works in this folder") from None
        for mode, (folder, row) in hours(a.out_dir, self.how).items():
            for r in rows:
                if r["mode"] == mode and r["sha256"] != row["sha256"]:
                    raise Refused(f"{folder.name} was made with another file for {mode}. Use another --out-dir")
        self.link = None
        if a.recorder_host:
            self.link = rec_link.Link(a.recorder_host, a.recorder_tools, a.recorder_dir, self.stopped)
        elif left := sorted(a.out_dir.glob(f"{ON_RECORDER}/hours-*")):
            raise Refused(f"{left[0].name} may still be on the recorder host. Give --recorder-host and the rest again, or delete "
                          f"{left[0]} to give that recording up")
        self.take_signals()

    def stopped(self):
        return signal.Signals(self.signum).name if self.signum else None

    def fetch_left(self):
        """What an earlier hour left on the recorder host."""
        for marker in sorted(self.a.out_dir.glob(f"{ON_RECORDER}/hours-*")) if self.link else []:
            folder = self.a.out_dir / marker.name
            if not folder.is_dir():
                raise Fault(f"{marker.name} may still be on the recorder host, but its folder is gone. Delete {marker} to give it up")
            rec_link.fetch(self.link, folder, marker)

    def take_signals(self):
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, _: setattr(self, "signum", n))

    def wait(self, ready, seconds, late):
        end = time.monotonic() + seconds
        while not ready():
            if self.signum:
                raise Interrupted(signal.Signals(self.signum).name)
            if time.monotonic() > end:
                raise Fault(late)
            time.sleep(POLL_S)

    def in_the_store(self):
        """Wait until every whole hour is in the store."""
        state = self.a.transfer_state
        for folder, _ in hours(self.a.out_dir, self.how).values() if state else []:
            def ready():
                if (state / "refused" / folder.name).exists():
                    raise Fault(f"the transfer refused {folder.name}: {(state / 'refused' / folder.name).read_text().strip()}")
                return (state / "sent" / folder.name).exists()
            if not ready():
                say(f"waiting for {folder.name} to be in the store")
                self.wait(ready, self.a.transfer_hours * 3600, f"{folder.name} is not in the store after {self.a.transfer_hours} hours")
                say(f"{folder.name} is in the store")

    def rest(self):
        """The player's rest, before the recorder starts."""
        if self.a.rehearse:
            return                              # its rest is kept in the folder of each hour
        try:
            r = rb_play.Rest(str(Path("~/.rb_play_rest.json").expanduser()), self.a.duty)
            left = r.seconds_left()
            r.f.close()
        except (rb_play.RadioError, OSError) as e:
            raise Fault(str(e)) from e
        if left:
            say(f"resting {left:.0f} s (duty limit)")
        end = time.monotonic() + left
        self.wait(lambda: time.monotonic() >= end, math.inf, "")

    def room(self, row):
        need = RECORD_BYTES * row["length_s"] * (1 + CHECK_SHARE) + SPARE_BYTES
        free = shutil.disk_usage(self.a.out_dir).free
        if free < need:
            raise Fault(f"{free / 1e9:.1f} GB free, but the next hour needs {need / 1e9:.1f}")
        if self.link:
            there = self.link.check()
            if there["missing"]:
                raise Fault(f"not on the recorder host, in {self.a.recorder_tools}: {' '.join(there['missing'])}")
            if there["busy"]:
                raise Fault(f"the receiver on the recorder host is in use: {', '.join(there['busy'])}. Nothing there was stopped")
            if there["free"] < need:
                raise Fault(f"{there['free'] / 1e9:.1f} GB free on the recorder host, but the next hour needs {need / 1e9:.1f}")

    def clock(self):
        if not self.link:
            return None
        c = self.link.clock()
        worst = abs(c["offset_s"]) + c["uncertainty_s"]
        say(f"clock of the recorder host: {c['offset_s']:+.4f} s, uncertainty {c['uncertainty_s']:.4f} s")
        if worst > CLOCK_S:
            raise Fault(f"the clocks of the two computers may differ by {worst:.3f} s, more than {CLOCK_S}. Set both from a time "
                        "server")
        return c

    def go(self):
        try:
            for row in self.rows:
                sent = 0
                while True:
                    self.fetch_left()
                    self.in_the_store()
                    if row["mode"] in hours(self.a.out_dir, self.how):
                        break
                    if sent > REPEATS:
                        raise Fault(f"{row['mode']} was sent {sent} times, and none was a whole hour")
                    self.room(row)
                    self.rest()
                    bench_run.check_file(row, self.a.set / row["file"])
                    if code := Hour(self.a, row, self, self.clock()).go():
                        return code
                    sent += 1
        except (Fault, Interrupted, Refused, OSError) as e:
            say(f"STOPPED: {e or type(e).__name__}. To go on after the cause is found: the same command.")
            return 1 if isinstance(e, Interrupted) else 3
        finally:
            self.lock.close()
        say(f"{'REHEARSAL, nothing was transmitted. ' if self.a.rehearse else ''}All {len(self.rows)} modes are done.")
        return 0


def plan(a, rows):
    if a.out_dir and (left := sorted(a.out_dir.glob(f"{ON_RECORDER}/hours-*"))):
        say(f"may still be on the recorder host, and is fetched first: {' '.join(p.name for p in left)}")
    for how, what in (("transmit", "sent"), ("rehearse", "rehearsed")):
        if done := hours(a.out_dir, how):
            say(f"{len(done)} modes {what} as a whole hour: {' '.join(done)}")
        if how == "transmit":
            rows = [r for r in rows if r["mode"] not in done]
    if not rows:
        return
    each = [r["key_s"] / a.duty + 2 * QUIET_S + bench_run.OVERHEAD_S for r in rows]
    say(f"{len(rows)} modes to send, {sum(r['key_s'] for r in rows) / 3600:.1f} h keyed, about {sum(each) / 3600:.1f} h in all: "
        f"{100 * sum(r['key_s'] for r in rows) / sum(each):.0f} % of the time on the air. Not in it: the player's check of each file, "
        "and a transfer that takes longer than the rest")
    say(f"recordings: {RECORD_BYTES * max(r['length_s'] for r in rows) / 1e9:.2f} GB per hour at most, "
        f"{RECORD_BYTES * sum(r['length_s'] for r in rows) / 1e9:.0f} GB in all")
    say("the SHA-256 of each file is compared before its hour, not now")


def main(argv=None):
    p = bench_run.options(__doc__)
    p.set_defaults(duty=rb_play.MAX_DUTY)
    p.add_argument("--transfer-state", type=Path, metavar="DIR", help="where the transfer reports; required with --transmit")
    p.add_argument("--transfer-hours", type=float, default=4, help="stop if a recording is not in the store after this time (default 4)")
    p.add_argument("--recorder-host", metavar="HOST", help="the computer with the SDRplay, as ssh takes it; no password may be needed")
    p.add_argument("--recorder-tools", metavar="DIR", help="the tools folder on that computer")
    p.add_argument("--recorder-dir", metavar="DIR", help="where that computer keeps a recording until it is fetched")
    a = bench_run.parsed(p, argv)
    given = [a.recorder_host, a.recorder_tools, a.recorder_dir]
    if any(given) and not all(given):
        p.error("--recorder-host, --recorder-tools and --recorder-dir go together")
    if a.recorder_host and a.rehearse and not a.real_receiver:
        p.error("--rehearse with --recorder-host needs --real-receiver: the simulated receiver is on this computer only")
    if a.transmit and not a.transfer_state:
        p.error("--transfer-state is required with --transmit")
    try:
        if a.transfer_state and not a.transfer_state.is_dir():
            raise Refused(f"{a.transfer_state} is not a folder")
        rows = read_set(a.set, a.modes.split(",") if a.modes else None)
        plan(a, rows)
        return 0 if a.plan else Test(a, rows).go()
    except (Refused, Fault) as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
