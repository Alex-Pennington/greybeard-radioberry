#!/usr/bin/env python3
"""Play the signal set of the 99-mode bench test one file after another while an SDRplay records. docs/BENCH_99.md.

    bench_run.py SET --plan                                                        reads the set; no radio
    bench_run.py SET --rehearse --dummy-load-confirmed --tx-freq HZ --out-dir DIR  a simulated radio; transmits nothing
    bench_run.py SET --transmit --dummy-load-confirmed --tx-freq HZ --out-dir DIR  THE REAL RADIO

Each run makes a folder DIR/bench-UTC with the recording, sent.jsonl (the schedule for cut.py), the player's logs and
recorder.log. Before each file a timer of systemd is armed that resets the FPGA. It is taken away only after the player
ended with 0. The run stops at the first fault, and says how to go on.

Exit codes: 0 all sent, 1 interrupted, 2 refused before anything was sent, 3 stopped by a fault.
"""
import argparse
import datetime
import hashlib
import json
import math
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rb_play  # noqa: E402

PLAYER, RECORDER = HERE / "rb_play.py", HERE / "rx_record.py"
REAL_PORT = 1024
CUT = ["/usr/bin/pinctrl", "set", "27", "op", "dl"]
NO_CUT = ["/usr/bin/true"]          # what the timer runs in a rehearsal
START_S = 15                        # allowed for the player's start, check and unkeyed session, before the timer cuts
OVERHEAD_S = 3                      # the same as it usually is, for the plan
QUIET_S = 5                         # recorded before the first burst and after the last
FILE_AT_S = (rb_play.LEAD + rb_play.FILL) * rb_play.EP2_PERIOD + 0.03          # from key-up to the file's first sample


class Refused(Exception):
    pass


class Fault(Exception):
    pass


class Interrupted(Exception):
    pass


def say(text):
    print(f"{datetime.datetime.now(datetime.timezone.utc):%H:%M:%S} {text}", flush=True)


# ---- the set ----

def check_file(row, path):
    """Compare a file with its manifest line, and add to the line where it is and how long it takes."""
    row["path"] = path
    with open(path, "rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != row["sha256"]:
            raise Refused(f"{row['file']} is not the file of the manifest: its SHA-256 differs")
    source = rb_play.Source(str(path))
    if source.frames % rb_play.PACKET:
        raise Refused(f"{row['file']} is not a whole number of packets of {rb_play.PACKET} samples, as "
                      "every file of the signal set is")
    row["key_s"], row["longest_s"] = rb_play.planned_seconds(source), rb_play.longest_seconds([source])
    source.f.close()
    if row["longest_s"] > rb_play.KEY_CEILING:
        raise Refused(f"{row['file']} could stay keyed {row['longest_s']:.1f} s, more than {rb_play.KEY_CEILING:.0f}")


def read_set(folder, first=None, only=None):
    try:
        rows = json.loads((folder / "manifest.json").read_text())["signals"]
        names = [r["mode"] for r in rows]
        for mode in [first] * bool(first) + (only or []):
            if mode not in names:
                raise Refused(f"{mode} is not in the set")
        rows = [r for r in rows[names.index(first) if first else 0:] if not only or r["mode"] in only]
        if not rows:
            raise Refused("no mode is left to send")
        for r in rows:
            check_file(r, folder / r["file"])
    except (OSError, ValueError, KeyError, rb_play.FileRefused) as e:
        raise Refused(f"cannot use the set: {e!r}") from e
    return rows


def schedule_line(row, start):
    """One line for cut.py. Its limits.py does not know Appendix D's ultra-short interleaver (D5U), and refuses the whole
    schedule for it. A mode of null is allowed and treated alike; the seed still says which mode it was."""
    mode = None if row["receiver"] == "appd" and row["tool_mode"].endswith("U") else row["tool_mode"]
    return json.dumps(dict(start=start, length_s=row["length_s"], receiver=row["receiver"], mode=mode, seed=row["seed"],
                           bytes=row["bytes"])) + "\n"


def pause(row, gap, duty):
    """Seconds between two bursts: the gap for cut.py, or the player's rest if that is longer."""
    return max(gap, row["key_s"] * (1 / duty - 1))


def run_seconds(rows, gap, duty):
    return 2 * QUIET_S + sum(r["key_s"] + OVERHEAD_S + pause(r, gap, duty) for r in rows)


# ---- the timer that cuts without this program ----

class Timer:
    def __init__(self, unit, command):
        self.unit, self.command = unit, command

    def call(self, *command):
        try:
            return subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Fault(f"the cut timer: {e}") from e

    def waiting(self):
        return self.call("systemctl", "is-active", self.unit + ".timer").stdout.strip() == "active"

    def arm(self, seconds):
        self.end = time.monotonic() + seconds
        r = self.call("sudo", "-n", "systemd-run", f"--unit={self.unit}", f"--on-active={seconds}",
                      "--timer-property=AccuracySec=100ms", *self.command)
        if r.returncode or not self.waiting():
            raise Fault(f"the cut timer could not be armed, so nothing was sent: {r.stderr.strip()}")

    def cancel(self):
        if not self.waiting():
            raise Fault("the cut timer had fired")
        r = self.call("sudo", "-n", "systemctl", "stop", self.unit + ".timer")
        if r.returncode or self.waiting():
            raise Fault(f"the cut timer could not be taken away: {r.stderr.strip()}")


# ---- the simulated radio and receiver ----

def simulated_radio(kind):
    radio = kind()

    class Look:                                  # the packets are looked at and not kept
        def append(self, p):
            radio.look(p)
    radio.received = Look()
    if radio.port == REAL_PORT:
        raise Refused("the simulated radio got the real one's port")
    radio.start()
    return radio


def simulated(noise_db=-80, loss_db=20):
    """A simulated radio on a free port, never 1024, and a pipe with what a receiver on its cable would give. Only for a
    recorder that reads the pipe: the signal waits in memory until it does."""
    import numpy as np
    from rb_play_selftest import LoadRadio
    lock, queue, rng = threading.Lock(), [], np.random.default_rng(1)
    noise = 10 ** (noise_db / 20) * (rng.normal(size=96000) + 1j * rng.normal(size=96000)) / math.sqrt(2)
    end, start = os.pipe()

    class Air(LoadRadio):
        starved = 0

        def look(self, p):
            was = self.keyed
            super().look(p)
            if self.keyed and p[:4] == b"\xef\xfe\x01\x02":
                v = np.frombuffer(p[16:520] + p[528:1032], ">i2").reshape(-1, 4)
                z = np.conj(v[:, 2] + 1j * v[:, 3]) / 32767 * 10 ** (-loss_db / 20)        # the radio mirrors
                with lock:
                    if not was:
                        queue.append(np.zeros(14400, complex))         # 0.3 s in hand for a busy computer
                    queue.append(z)

        def receiver(self):
            began, made = time.monotonic(), 0
            try:
                while True:
                    n = min(int((time.monotonic() - began) * 48000) - made, 48000)
                    if n < 480:
                        time.sleep(0.02)
                        continue
                    with lock:
                        z, on = np.concatenate([*queue, np.zeros(0, complex)]), self.keyed
                        queue[:] = [z[n:]] if len(z) > n else []
                    if on and len(z) < n:
                        self.starved += 1
                    out = noise[(made + np.arange(n)) % len(noise)]
                    out[:len(z[:n])] += z[:n]
                    made += n
                    os.write(start, np.rint(np.stack([out.real, out.imag], 1) * 32767).astype("<i2").tobytes())
            except OSError:                      # the recorder has ended
                pass
    radio = simulated_radio(Air)
    threading.Thread(target=radio.receiver, daemon=True).start()
    return radio, end


# ---- the run ----

class Run:
    def __init__(self, a, rows, name="bench-{}"):
        self.a, self.rows, self.signum, self.player, self.recorder, self.air = a, rows, None, None, None, None
        self.name = name.format(f"{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%S_%f}")
        self.folder = a.out_dir / self.name
        self.folder.mkdir(parents=True)
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, _: setattr(self, "signum", n))

    def look(self):
        if self.signum:
            raise Interrupted(signal.Signals(self.signum).name)
        if self.recorder.poll() is not None:
            raise Fault(f"the recorder ended with exit code {self.recorder.returncode}: see recorder.log")

    def sleep(self, seconds):
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            self.look()
            time.sleep(min(left, 0.1))

    def recorder_source(self):
        """Where the recorder gets its samples: the options for it, and its standard input."""
        a, source, stdin = self.a, [], subprocess.DEVNULL
        if a.rehearse and a.real_receiver:
            from rb_play_selftest import LoadRadio
            self.air = simulated_radio(LoadRadio)            # nobody would read its signal, so none is made
        elif a.rehearse:
            self.air, stdin = simulated()
        if a.rehearse and not a.real_receiver:
            source = ["--source", "stdin", "--format", "cs16", "--audio-offset-hz", "0"]
        else:
            source = ["--source", "sdrplay", "--freq", str(a.tx_freq), "--lna-state", str(a.lna_state),
                      "--if-gain-reduction", str(a.if_gain_reduction)]
            for name, value in (("--antenna", a.antenna), ("--serial", a.serial)):
                source += [name, value] if value else []
        return source, stdin

    def start_recorder(self):
        a = self.a
        source, stdin = self.recorder_source()
        with open(self.folder / "recorder.log", "w") as log:
            # A session of its own: Ctrl-C must reach this program first, so that the end of the last burst is recorded.
            self.recorder = subprocess.Popen(
                [sys.executable, str(RECORDER), *source, "--rate", "48000", "--audio", "--audio-gain-db", str(a.audio_gain_db),
                 "--out-dir", str(self.folder), "--name", "rx"], stdin=stdin, stdout=log, stderr=log, start_new_session=True)
        if stdin != subprocess.DEVNULL:
            os.close(stdin)
        def size():
            return sum(f.stat().st_size for f in self.folder.glob("rx-*-00000.c*"))
        end = time.monotonic() + 30
        while size() < 48000:
            self.look()
            if time.monotonic() > end:
                raise Fault("the recorder writes nothing: see recorder.log")
            time.sleep(0.1)
        self.sleep(QUIET_S)

    def player_command(self, row):
        a = self.a
        command = [sys.executable, str(PLAYER), "--tx-freq", str(a.tx_freq), "--drive", str(a.drive), "--peak", str(a.peak),
                   "--duty", str(a.duty), "--log-dir", str(self.folder)]
        if a.dummy_load_confirmed:
            command.append("--dummy-load-confirmed")
        if a.rehearse:
            command += ["--port", str(self.air.port), "--cut-command", "true", "--state", str(self.state())]
        return [*command, str(row["path"])]

    def state(self):
        return self.folder / "rest.json" if self.a.rehearse else Path("~/.rb_play_rest.json").expanduser()

    def rest(self):
        """The player would wait too, but with the timer already running."""
        try:
            r = rb_play.Rest(str(self.state()), self.a.duty)
            left = r.seconds_left()
            r.f.close()
        except (rb_play.RadioError, OSError) as e:
            raise Fault(str(e)) from e
        self.sleep(left)

    # What hours_run.py does in another way: arm, watch, check_end, note, go_on.

    def arm(self, i, row):
        timer = Timer(f"{self.name}-{i}", NO_CUT if self.a.rehearse else CUT)
        timer.arm(math.ceil(row["longest_s"] + START_S))
        return timer

    def watch(self, timer, row):
        """Called all the time while the player runs. Returns the timer that is to be taken away after it."""
        return timer

    def check_end(self, code, out):
        """The player has ended. After a Fault from here the timer stays armed."""
        if code:
            raise Fault(f"the player ended with exit code {code}: see player.log")

    def note(self, row, start, code):
        with open(self.folder / "sent.jsonl", "a") as f:
            f.write(schedule_line(row, start.isoformat()))
            f.flush()
            os.fsync(f.fileno())

    def send(self, i, row):
        self.rest()
        timer = self.arm(i, row)
        say(f"{i}/{len(self.rows)} {row['mode']}: {row['length_s']:.1f} s")
        try:
            with open(self.folder / "player.log", "a") as log:
                self.player = p = subprocess.Popen(self.player_command(row), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                   stderr=log, text=True, start_new_session=True)
            try:
                while p.poll() is None:          # its one line of output fits in the pipe
                    self.look()
                    timer = self.watch(timer, row)
                    if time.monotonic() > timer.end + 5:
                        raise Fault("the player did not end")
                    time.sleep(0.05)
            finally:
                if p.poll() is None:
                    p.terminate()                # it unkeys, then ends
                    try:
                        p.wait(10)
                    except subprocess.TimeoutExpired:
                        p.kill()                 # then its cutoff cuts
            with p.stdout:
                out = p.stdout.read()
            self.check_end(p.returncode, out)
            timer.cancel()
        except BaseException:
            say(f"The cut timer stays armed and resets the FPGA within {timer.end - time.monotonic():.0f} s." if not self.a.rehearse else
                "The timer stays armed. In a rehearsal it does nothing.")
            raise
        try:
            log = json.loads(out.splitlines()[-1])
            start = datetime.datetime.fromisoformat(log["key_utc"]) + datetime.timedelta(seconds=FILE_AT_S)
        except (IndexError, ValueError, KeyError, TypeError) as e:
            raise Fault(f"the player gave no usable report: {e!r}") from e
        self.note(row, start, p.returncode)

    def go_on(self, done):
        return f"{done} sent. To go on after the cause is found: the same command with --from {self.rows[done]['mode']}."

    def end_recorder(self):
        """End the recorder and let it close its files. They are in the folder when this returns."""
        if self.recorder and self.recorder.poll() is None:
            self.recorder.send_signal(signal.SIGTERM)
            try:
                self.recorder.wait(60)
            except subprocess.TimeoutExpired:
                self.recorder.kill()

    def stop_recorder(self):
        self.end_recorder()
        for path in self.folder.glob("rx-*-run.json"):
            report = json.loads(path.read_text())
            say("recorder: " + ", ".join(f"{k} {report[k]}" for k in
                                         ("gap_count", "clipped_samples", "audio_clipped_samples") if k in report)
                + f", overloads {(report.get('source') or {}).get('overloads', 'not known')}")
        if self.air:
            self.air.quit = True
            say(f"simulated radio: {self.air.fpga.underruns} underruns"
                + ("" if self.a.real_receiver else f", {self.air.starved} breaks"))

    def go(self):
        code, done = 0, 0
        try:
            self.start_recorder()
            for i, row in enumerate(self.rows, 1):
                self.send(i, row)
                done = i
                self.sleep(max(QUIET_S, 0 if i == len(self.rows) else pause(row, self.a.gap, self.a.duty)))
        except (Fault, Interrupted, OSError) as e:
            code = 1 if isinstance(e, Interrupted) else 3
            say(f"STOPPED: {e or type(e).__name__}")
            if done < len(self.rows):
                say(f"{self.go_on(done)} If the FPGA was reset, restart the Pi first.")
        finally:
            self.stop_recorder()
        say(f"{'REHEARSAL, nothing was transmitted. ' if self.a.rehearse else ''}Files: {self.folder}")
        return code


def options(text):
    """The options that hours_run.py has too."""
    p = argparse.ArgumentParser(description=text, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    p.add_argument("set", type=Path, help="folder with manifest.json and the WAV files")
    how = p.add_mutually_exclusive_group(required=True)
    how.add_argument("--plan", action="store_true", help="only check the set and print the length of the run")
    how.add_argument("--rehearse", action="store_true", help="simulated radio and receiver; the timer runs /usr/bin/true")
    how.add_argument("--transmit", action="store_true", help="the real radio")
    p.add_argument("--dummy-load-confirmed", action="store_true",
                   help="passed on to the player, which demands it: the attenuator and its load are on RF-OUT, no antenna, no amplifier")
    p.add_argument("--tx-freq", type=int, help="Hz")
    p.add_argument("--out-dir", type=Path)
    p.add_argument("--modes", help="only these, separated by commas")
    p.add_argument("--drive", type=int, default=0, help="default 0, which still transmits")
    p.add_argument("--peak", type=float, default=0.1, help="largest magnitude of every file (default 0.1)")
    p.add_argument("--duty", type=float, default=0.5, help="largest keyed share of the time (default %(default)s)")
    p.add_argument("--real-receiver", action="store_true", help="with --rehearse: record from the SDRplay, which then hears no signal")
    p.add_argument("--audio-gain-db", type=float, default=0)
    p.add_argument("--antenna")
    p.add_argument("--serial")
    p.add_argument("--lna-state", type=int, default=3)
    p.add_argument("--if-gain-reduction", type=int, default=40)
    return p


def parsed(p, argv):
    a = p.parse_args(argv)
    if not 0 < a.duty <= rb_play.MAX_DUTY:
        p.error(f"--duty must be above 0 and at most {rb_play.MAX_DUTY}")
    if a.real_receiver and not a.rehearse:
        p.error("--real-receiver goes with --rehearse")
    if not a.plan:
        if not a.dummy_load_confirmed:
            p.error("--dummy-load-confirmed is required")
        if a.tx_freq is None or a.out_dir is None:
            p.error("--tx-freq and --out-dir are required")
    if a.out_dir:
        a.out_dir = a.out_dir.resolve()
    a.set = a.set.resolve()
    return a


def main(argv=None):
    p = options(__doc__)
    p.add_argument("--from", dest="first", metavar="MODE", help="begin at this mode")
    p.add_argument("--gap", type=float, default=10, help="least seconds between bursts (default 10; cut.py asks for 9)")
    a = parsed(p, argv)
    if a.gap < 9:
        p.error("--gap must be 9 or more, or cut.py cannot part the bursts")
    try:
        rows = read_set(a.set, a.first, a.modes.split(",") if a.modes else None)
    except Refused as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        return 2
    seconds = run_seconds(rows, a.gap, a.duty)
    say(f"{len(rows)} modes, {sum(r['key_s'] for r in rows) / 60:.1f} min keyed, about {seconds / 60:.0f} min in all, "
        f"longest key {max(r['key_s'] for r in rows):.1f} s")
    return 0 if a.plan else Run(a, rows).go()


if __name__ == "__main__":
    sys.exit(main())
