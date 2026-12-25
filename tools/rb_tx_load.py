#!/usr/bin/env python3
"""Short transmit test tones into a dummy load, recording what the receiver hears meanwhile.

For the bare Radioberry only: a 50 ohm load on RF-OUT, no antenna and no amplifier connected.
Keys for at most 5 s, then unkeys and stops. The PA and tuner bits cannot be set.

The host program repeats the key command until told otherwise, even if this tool has died. So a
separate process resets the FPGA if this tool dies, stalls for 0.5 s, or stays keyed too long.

Exit codes: 0 done, 1 interrupted, 2 refused or a radio error, 5 the cutoff fired or failed.
"""
import argparse
import ctypes
import datetime
import json
import os
import queue
import resource
import select
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time

import numpy as np

import rb_rx
from rb_rx import EP2_PERIOD, SIZE, SYNC, KeyActive, RadioError, TransmitRefused

TX_FREQ = 0x02
KEYED_ALLOWED = rb_rx.ALLOWED | {TX_FREQ}
MAX_KEY = 5.0
QUIET = 0.5                               # receive only, before and after
CUT = "sudo -n pinctrl set 27 op dl"      # FPGA nCONFIG low: the FPGA loses its program
CUT_TRY, CUT_PAUSE = 2.0, 0.5             # s: for one try, and before the next
CUT_AT_ONCE = 5                           # tries that may hang at the same time
PRIORITY, CUTOFF_PRIORITY = 10, 20        # real-time, where the system allows it: the cutoff comes first
CUT_DONE = 9                              # exit code of the cutoff process: the cut command succeeded


RESTARTED_HELP = "the driver and the radio program were restarted since the cutoff last fired"


def check_request(tx_freq, drive, amp, tones, key):
    if not 1_800_000 <= tx_freq <= 30_000_000:
        raise ValueError("tx frequency must be 1.8 to 30 MHz")
    if not 0 <= drive <= 255:
        raise ValueError("drive must be 0 to 255")
    if not 0 <= amp <= 1:
        raise ValueError("amp must be 0 to 1")
    if not 0 < key <= MAX_KEY:
        raise ValueError(f"key must be 0 to {MAX_KEY:.0f} s")
    if not tones or any(abs(f) > 20000 for f in tones):
        raise ValueError("one or more tones within 20 kHz of the carrier")


def tone_samples(start, tones, amp):
    """126 complex samples at 48 kHz; the peak of the sum is amp."""
    t = np.arange(start, start + 126) / 48000
    return amp / len(tones) * sum(np.exp(2j * np.pi * f * t) for f in tones)


def keyed_packet(seq, registers, iq):
    a = np.zeros((126, 4), ">i2")
    a[:, 2] = np.round(iq.real * 32767)
    a[:, 3] = np.round(iq.imag * 32767)
    out = b"\xef\xfe\x01\x02" + seq.to_bytes(4, "big")
    for f, (c0, data) in enumerate(registers):
        out += SYNC + bytes([c0 | 1]) + data + a[f * 63:f * 63 + 63].tobytes()
    return out


def check_keyed(p):
    if len(p) != SIZE or p[:4] != b"\xef\xfe\x01\x02":
        raise TransmitRefused("not a full data packet")
    for f in (8, 520):
        c0 = p[f + 3] & 0xFE
        if p[f:f + 3] != SYNC or c0 not in KEYED_ALLOWED:
            raise TransmitRefused(f"register 0x{c0:02x} not allowed")
        if c0 == rb_rx.DRIVE_PA and any(p[f + 5:f + 8]):
            raise TransmitRefused("PA, tuner or filter bits set")


# ---- the cutoff: a second process that resets the FPGA when the first one cannot unkey ----

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


class Teller:
    """Writes lines to one place in a thread of its own: a blocked terminal or a hung SD card holds up nobody."""

    def __init__(self, path):
        self.path, self.lines = path, queue.Queue(100)
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        while True:
            line = self.lines.get()
            try:
                if self.path is None:
                    os.write(2, (line + "\n").encode())
                else:
                    with open(self.path, "a") as f:
                        f.write(line + "\n")
            except (OSError, ValueError):
                pass
            self.lines.task_done()


_tellers = {}


def tell(path, line):
    """Hand a line over for this file, or for the terminal if path is None. Never waits and never fails."""
    try:
        if path not in _tellers:
            _tellers[path] = Teller(path)
        _tellers[path].lines.put_nowait(line)
    except Exception:           # it is stuck and its queue is full, or there is no thread to be had
        pass


def say(text):
    tell(None, text)


def wait_told(seconds):
    end = time.monotonic() + seconds
    while any(t.lines.unfinished_tasks for t in _tellers.values()) and time.monotonic() < end:
        time.sleep(0.01)


def cut_mark(port):
    """This file exists from the first cut until the operator says that the radio was restarted. It is in
    memory: it works with a hung SD card, and is gone after a restart of the Pi, which reloads the FPGA too."""
    return f"/dev/shm/rb_cut.{port}"


def warn_cut_command(program, command):
    if command != CUT:
        print(f"{program}: WARNING: the cutoff will run '{command}', not the FPGA reset '{CUT}'", file=sys.stderr, flush=True)


def check_not_cut(port, restarted):
    path = cut_mark(port)
    if restarted and os.path.exists(path):
        when = datetime.datetime.fromtimestamp(os.path.getmtime(path), datetime.timezone.utc)
        os.unlink(path)
        print(f"rb cutoff: --restarted-after-cut has cleared the mark of the cut on {when:%Y-%m-%d %H:%M:%S} UTC. Leave this "
              "option out next time", file=sys.stderr, flush=True)
    if os.path.exists(path):
        raise RadioError("the cutoff has reset the FPGA, so the next power is unknown. Restart the driver and the radio "
                         "program, then add --restarted-after-cut")


def report_cut(text, mark=None, log=None):
    """Tell the terminal and these two files. Nothing here may stop the cutoff or hold it up."""
    line = f"{utc()} {text}"
    if mark:                        # in memory, so written at once
        try:
            with open(mark, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass
    say("rb cutoff: " + line)
    if log:
        tell(log, line)


def real_fork():
    """Runs in the new process, see Try. There is nothing to do."""


class Try:
    """One run of the cut command. Even its start can hang, with the SD card, so that is done in a thread.

    Python prefers vfork() for the start, and 3.11.2 (Bookworm) holds the interpreter lock until the new program is running:
    a start that hangs would freeze the whole cutoff. With a preexec_fn Python has to use a real fork(), because the function
    runs in the new process. That is a public option; should it ever go away, each try fails with a message."""

    def __init__(self, command):
        self.command, self.process, self.error = command, None, None
        try:
            threading.Thread(target=self.start, daemon=True).start()
        except Exception:           # no thread to be had
            self.start()

    def start(self):
        try:
            self.process = subprocess.Popen(shlex.split(self.command), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=real_fork)
        except Exception as e:
            self.error = repr(e)

    def code(self):
        """The exit code, or why it did not start; None while it runs or is still starting."""
        return self.error or (self.process and self.process.poll())

    def kill(self):
        try:
            self.process and self.process.kill()
        except OSError:             # not allowed for sudo, which runs as root; so do not wait for it
            pass


def cut(fd, command, port, log, reason=""):
    """Run the cut command again and again until it succeeds. The radio may be keyed: never give up.
    Every round tries first and reports then. Only the player's pipe is closed before: that cannot hang, and a try's new
    process would get a copy of it. Stuck before its command starts, it would keep the pipe open and the player keyed."""
    files = cut_mark(port), log
    tries, n, rounds, fault = [], 0, 0, None
    while True:
        try:
            if rounds:
                time.sleep(CUT_PAUSE)
            rounds += 1
            if fd is not None:
                closing, fd = fd, None
                try:
                    os.close(closing)           # the player's next beat fails, and it unkeys
                except OSError:
                    pass
            tries = [t for t in tries if t.code() in (None, 0)]     # a slow earlier try may still succeed
            new = None
            if len(tries) < CUT_AT_ONCE:
                n += 1
                new = Try(command)
                tries.append(new)
            end = time.monotonic() + CUT_TRY
            if rounds == 1:
                report_cut("cutting: resetting the FPGA" + reason, *files)
            if fault:
                told, fault = fault, None
                report_cut(f"fault in the cutoff: {told}. THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER. Trying again")
            why = None
            while why is None:
                codes = [t.code() for t in tries]
                if 0 in codes:
                    report_cut(f"the cut command succeeded, try {n}", *files)
                    wait_told(1)
                    os._exit(CUT_DONE)
                if new and codes[-1] is not None:
                    why = f"exit code {codes[-1]}" if isinstance(codes[-1], int) else codes[-1]
                elif time.monotonic() > end:
                    why = f"no end within {CUT_TRY:.0f} s"
                    if new:
                        new.kill()
                    else:
                        why = f"{len(tries)} tries hang, and a new one has to wait until one of them ends"
                time.sleep(0.01)
            report_cut(f"THE CUT COMMAND FAILED, try {n} ({why}). THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER. "
                       "Trying again", *(files if rounds <= 20 or rounds % 100 == 0 else ()))
        except BaseException as e:              # a fault in this program must not end it either
            fault = repr(e)


def cutoff(fd, command, limit, port, log):
    """The second process. Heartbeats arrive on fd; 'd' means safely unkeyed. Anything else cuts."""
    reason = ""
    try:
        end = time.monotonic() + limit
        while (left := end - time.monotonic()) > 0:
            if not select.select([fd], [], [], min(0.5, left))[0]:
                break
            data = os.read(fd, 4096)
            if b"d" in data:
                os._exit(0)
            if not data:
                break
    except BaseException as e:      # whatever is wrong here, cut
        reason = f" ({e!r})"
    cut(fd, command, port, log, reason)


def rename(name):
    """Give this process a name and a command line of its own, so that killing the player by name spares it."""
    with open("/proc/self/comm", "w") as f:
        f.write(name)
    with open("/proc/self/stat") as f:
        start, end = map(int, f.read().rsplit(")", 1)[1].split()[45:47])
    with open("/proc/self/cmdline", "rb") as f:
        if not start or ctypes.string_at(start, end - start) != f.read():
            return                  # not where the kernel keeps it
    ctypes.memmove(start, name.encode()[:end - start - 1].ljust(end - start, b"\0"), end - start)


def check_cut_command(command):
    """Refuse to start if the cutoff could not work. Does not run the command."""
    try:
        words = shlex.split(command)
    except ValueError as e:
        raise RadioError(f"cannot read the cutoff command {command!r}: {e}") from None
    if not words or not shutil.which(words[0]):
        raise RadioError(f"cutoff command not found: {command}")
    if words[:2] == ["sudo", "-n"]:
        # A password typed a moment ago does not count for the cutoff: -k and a session of its own leave it out here too.
        if subprocess.run(["sudo", "-k", "-n", "-l", *words[2:]], capture_output=True, start_new_session=True).returncode:
            raise RadioError(f"no permission to run the cutoff command without a password: {command}")


def real_time(priority):
    """None, or why it is not allowed."""
    try:
        os.sched_setscheduler(0, os.SCHED_FIFO, os.sched_param(priority))
    except OSError as e:
        return f"NO: {e.strerror}"


def normal_priority():
    """Give up a real-time priority that came from whoever started this program. That is always allowed.
    Leave any other: Linux may forbid the way from idle priority back to normal."""
    if (policy := os.sched_getscheduler(0)) & ~os.SCHED_RESET_ON_FORK in (os.SCHED_FIFO, os.SCHED_RR):
        os.sched_setscheduler(0, os.SCHED_OTHER | policy & os.SCHED_RESET_ON_FORK, os.sched_param(0))


def lock_memory():
    """Keep what is in memory there, so that a slow SD card cannot hold this process up. None, or why not.
    Only without a limit: with one, asking for more memory could fail while keyed."""
    if os.geteuid() and resource.getrlimit(resource.RLIMIT_MEMLOCK)[0] != resource.RLIM_INFINITY:
        return "NO: the memlock limit is not unlimited"
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.mlockall(1 | 2 | 4):    # current, future, and only pages in use: all of them would be 250 MB
        return f"NO: {os.strerror(ctypes.get_errno())}"


def shows_key(p):
    """The radio's packets have a place for its key state. Unproven: whether this radio fills it in.
    A cut FPGA reads as all ones, its key flag too: that is not the radio's key."""
    return (len(p) == SIZE and p[:4] == b"\xef\xfe\x01\x06" and any(p[f] & 0x81 == 1 for f in (11, 523))
            and not rb_rx.all_ones(p))


class Cutoff:
    """Starts cutoff() in its own process. Make it before any thread; the first beat arms it."""

    def __init__(self, command, limit, port, log):
        r, self.w = os.pipe()
        missing = {"real_time_priority": real_time(CUTOFF_PRIORITY), "memory_locked": lock_memory()}
        self.system = {k: v or "yes" for k, v in missing.items()}
        for k, v in missing.items():
            if v:
                print(f"rb cutoff: WARNING: {k}: {v}. A busy computer can delay the signal and the cutoff. "
                      "See docs/RB_PLAY.md", file=sys.stderr, flush=True)
        signals = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
        old = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        self.pid = os.fork()
        if self.pid == 0:
            try:
                os.close(self.w)
                os.setsid()
                _tellers.clear()            # their threads are not in this process
                try:
                    rename("rb_cutoff")
                except (OSError, ValueError):
                    pass
                lock_memory()               # is not inherited; the priority is
                for s in signals:
                    signal.signal(s, signal.SIG_IGN)
                signal.pthread_sigmask(signal.SIG_SETMASK, old)
                if os.read(r, 1) in (b"", b"d"):
                    os._exit(0)
                while True:                 # armed: from here on only a cut or a "d" ends this process
                    try:
                        cutoff(r, command, limit, port, log)
                    except BaseException:
                        time.sleep(0.1)
            finally:
                os._exit(10)
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
        os.close(r)
        if missing["real_time_priority"]:           # never this process alone, above its cutoff
            normal_priority()
        else:
            real_time(PRIORITY)
        os.set_blocking(self.w, False)      # a stopped cutoff must not block the player while keyed
        self.code = None
        self.state = "not armed"
        self.beat_at = 0.0

    def poll(self):
        """True while the process is there and running."""
        if self.code is None:
            pid, status = os.waitpid(self.pid, os.WNOHANG | os.WUNTRACED)
            if pid and os.WIFSTOPPED(status):
                return False
            if pid:
                self.code = os.waitstatus_to_exitcode(status)
        return self.code is None

    def beat(self):
        try:
            os.write(self.w, b"k")
            self.state, self.beat_at = "armed", time.monotonic()
        except OSError as e:
            raise RadioError("the cutoff process is gone, or has started to cut") from e

    def finish(self, unkeyed, meanwhile):
        """Release it if the radio is known to be unkeyed; otherwise the closed pipe makes it cut.
        Calls meanwhile() again and again while it waits. Only a cut command that succeeded counts as fired."""
        if unkeyed:
            try:
                os.write(self.w, b"d")
            except OSError:
                pass
        os.close(self.w)
        end = time.monotonic() + 10
        self.poll()
        while self.code is None and time.monotonic() < end:
            os.kill(self.pid, signal.SIGCONT)       # it may have been paused
            meanwhile()
            self.poll()
        if self.code == 0:
            self.state = "not needed" if self.state == "armed" else self.state
        elif self.code == CUT_DONE:
            self.state = "fired"
        elif self.code is None:
            self.state = f"FAILED: no cut command has succeeded; process {self.pid} goes on trying"
        else:
            self.state = f"FAILED: the cutoff process ended ({self.code})"

    def used(self):
        return self.state not in ("not needed", "not armed")


class LoadTest(rb_rx.Receiver):
    def __init__(self, a):
        super().__init__(a.port, a.rx_freq, a.rate, a.gain)
        self.a = a
        self.registers = [r for r in self.registers if r[0] != rb_rx.DRIVE_PA]
        self.idle = self.registers + [(rb_rx.DRIVE_PA, bytes(4))]
        self.live = self.registers + [(rb_rx.DRIVE_PA, bytes([a.drive, 0, 0, 0])),
                                      (TX_FREQ, a.tx_freq.to_bytes(4, "big"))]
        self.registers = self.idle
        self.tx_samples = 0
        self.key_active_seen = 0
        self.at_key_up = 0, 0               # packets received, and those that showed the key
        self.unkey_confirmed, self.unkey_reason = False, "not keyed"
        self.cut = self.unkey_at = self.unkey_utc = self.samples_after_cut = None
        self.heard_at = 0.0                 # when samples last arrived
        self.ones_before_cut = False        # the samples were all -1 when the cutoff took its last beat

    now = staticmethod(time.monotonic)

    def receive(self, wait):
        """Every packet that is waiting; waits for the first one."""
        got = []
        while len(got) < 1000 and select.select([self.sock], [], [], wait)[0]:
            got.append(self.sock.recv(2048))
            wait = 0
            if got[-1][:4] == b"\xef\xfe\x01\x06":
                self.heard_at = time.monotonic()
        return got

    def send_keyed(self):
        k = self.tx_seq * 2 % len(self.live)
        regs = [self.live[k], self.live[(k + 1) % len(self.live)]]
        p = keyed_packet(self.tx_seq, regs, tone_samples(self.tx_samples, self.a.tone, self.a.amp))
        check_keyed(p)
        self.sock.sendto(p, self.addr)
        self.tx_seq += 1
        self.tx_samples += 126

    def keep(self, p):
        """Write what was received to the file. True if it was samples."""
        if shows_key(p):
            self.key_active_seen += 1
            p = p[:11] + bytes([p[11] & 0xFA]) + p[12:523] + bytes([p[523] & 0xFA]) + p[524:]
        iq = self.accept(p)
        if iq is not None:
            self.out.write(iq.tobytes())
        return iq is not None

    def phase(self, seconds, send, beat=None):
        """Send at the 48 kHz pace for this long, writing whatever is received."""
        start = next_send = last_data = time.monotonic()
        while (now := time.monotonic()) - start < seconds:
            while now >= next_send:
                send()
                next_send += EP2_PERIOD
            if beat is not None:
                beat()
            try:
                p = self.sock.recv(2048)
            except TimeoutError:
                p = b""
            if self.keep(p):
                last_data = self.heard_at = now
            elif now - last_data > 1.0:
                raise RadioError("no samples for 1 s")

    def unkey(self):
        """Send unkeyed packets for 0.5 s: the radio program repeats its key state every 0.1 s.
        False if the cutoff must act: the radio or its FPGA was gone at the end, or still showed its key.
        True does not prove that it unkeyed. unkey_confirmed says that, and needs a radio that shows its key."""
        start, heard, last = self.now(), 0, b""
        packets, shown = self.packets - self.at_key_up[0], self.key_active_seen - self.at_key_up[1]
        while (now := self.now()) - start < QUIET:
            try:
                self.send_registers()
                if self.unkey_at is None:
                    self.unkey_at, self.unkey_utc = now, utc()
                got = self.receive(EP2_PERIOD)
                if now - start > QUIET / 2:
                    heard += len(got)
                    last = got[-1] if got else last
                self.cut.beat()
                if got:
                    self.ones_before_cut = rb_rx.all_ones(got[-1])
                for p in got:
                    self.keep(p)
            except (OSError, RadioError, KeyActive):    # nothing may break into the unkeying
                pass
        if not heard:
            self.unkey_reason = "no packets from the radio while unkeying"
        elif rb_rx.all_ones(last):
            self.unkey_reason = "every sample is -1: the FPGA was cut or is not loaded, so it cannot show that it unkeyed"
        elif shows_key(last):
            self.unkey_reason = "the radio still shows its key"
        elif shown <= packets / 2:
            self.unkey_reason = "the radio did not show its key while keyed, so it cannot show that it unkeyed"
            return True
        else:
            self.unkey_confirmed, self.unkey_reason = True, "the radio showed its key while keyed, and then no more"
            return True
        return False

    def ask_unkeyed(self):
        """One more unkeyed packet, while the cutoff works."""
        try:
            self.send_registers()
        except OSError:
            pass
        time.sleep(EP2_PERIOD)

    def look_after_cut(self):
        """The cut command's exit code does not prove that the radio stopped. See if its samples did."""
        before = self.heard_at > self.cut.beat_at - 0.1     # still arriving at the last beat the cutoff took
        seen, start = set(), time.monotonic()
        while (now := time.monotonic()) - start < 1:
            try:
                got = self.receive(0.05)
            except OSError:                 # the radio program is gone
                time.sleep(0.05)
                continue
            if now - start > 0.3:           # after what was still waiting in the socket
                seen.update(p[i:i + 6] for p in got if p[:4] == b"\xef\xfe\x01\x06" for i in range(16, 520, 8))
        self.samples_after_cut = "STILL ARRIVING" if len(seen) > 1 else \
            "all -1 already before the cut" if seen and self.ones_before_cut else "constant" if seen else \
            "stopped" if before else "had stopped before the cut"

    def finish(self, unkeyed):
        """End the cutoff's work, and look at the radio if it had to cut."""
        self.cut.finish(unkeyed, self.ask_unkeyed)
        if self.cut.used():
            self.look_after_cut()

    def cut_report(self):
        """The two facts about a cut, apart from each other."""
        text = f"cutoff {self.cut.state}; samples from the radio: {self.samples_after_cut}"
        if self.cut.state != "fired" or self.samples_after_cut not in ("stopped", "constant"):
            text += ". THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER"
        return text

    def warn_unconfirmed(self, program):
        """A cut has its own report."""
        if self.unkey_at and not self.unkey_confirmed and not self.cut.used():
            say(f"{program}: the end of the transmission is not confirmed: {self.unkey_reason}. Look at the second receiver "
                "or the meter: if there still is a carrier, SWITCH OFF THE RADIO'S POWER")
            wait_told(0.5)

    def run(self, out, log):
        self.out = out
        for _ in range(4):
            self.send_registers()
            time.sleep(0.005)
        self.send(rb_rx.START)
        marks = []
        try:
            self.phase(QUIET, self.send_registers)
            if not self.varied:
                raise RadioError("the radio's samples never change: is its FPGA loaded?")
            self.cut = Cutoff(self.a.cut_command, self.a.key + 2 * QUIET + 1, self.a.port, log)
            marks.append(self.samples)
            self.at_key_up = self.packets, self.key_active_seen
            unkeyed = False
            try:
                self.cut.beat()
                self.phase(self.a.key, self.send_keyed, self.cut.beat)
            finally:
                marks.append(self.samples)
                try:
                    unkeyed = self.unkey()
                finally:
                    self.finish(unkeyed)
            if not self.cut.used():
                self.phase(QUIET, self.send_registers)
        finally:
            self.stop()
        return marks


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0], allow_abbrev=False)
    p.add_argument("--dummy-load-confirmed", action="store_true",
                   help="required: load on RF-OUT, no antenna, no amplifier")
    p.add_argument("--tx-freq", type=int, required=True)
    p.add_argument("--rx-freq", type=int, required=True)
    p.add_argument("--drive", type=int, default=0, help="0 to 255; the radio uses the top 4 bits")
    p.add_argument("--amp", type=float, default=0.5, help="peak of the transmit samples, 0 to 1")
    p.add_argument("--tone", type=float, action="append", help="Hz from the carrier; repeat for two tones")
    p.add_argument("--key", type=float, default=1.0, help="seconds keyed, at most 5")
    p.add_argument("--gain", type=int, default=-12)
    p.add_argument("--rate", type=int, choices=sorted(rb_rx.RATES), default=48000)
    p.add_argument("--out", required=True)
    p.add_argument("--port", type=int, default=1024)
    p.add_argument("--cut-command", default=CUT)
    p.add_argument("--restarted-after-cut", action="store_true", help=RESTARTED_HELP)
    a = p.parse_args()
    a.tone = a.tone or [0.0]
    if not a.dummy_load_confirmed:
        p.error("--dummy-load-confirmed is required")
    try:
        check_request(a.tx_freq, a.drive, a.amp, a.tone, a.key)
    except ValueError as e:
        p.error(str(e))

    def interrupted(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)

    t, code = None, 0
    try:
        rb_rx.hold_radio(a.port)
        warn_cut_command("rb_tx_load", a.cut_command)
        check_not_cut(a.port, a.restarted_after_cut)
        check_cut_command(a.cut_command)
        t = LoadTest(a)
        radio = t.discover()
        with open(a.out, "wb") as out:
            marks = t.run(out, a.out + ".cutoff.log")
    except KeyboardInterrupt:
        print("rb_tx_load: interrupted", file=sys.stderr)
        code = 1
    except (RadioError, TransmitRefused, KeyActive, OSError) as e:
        print(f"rb_tx_load: {e}", file=sys.stderr)
        code = 2
    if t and t.cut:
        t.warn_unconfirmed("rb_tx_load")
    if t and t.cut and t.cut.used():
        print(f"rb_tx_load: {t.cut_report()}", file=sys.stderr)
        code = 5
    if code:
        return code
    meta = {"tx_freq": a.tx_freq, "freq_hz": a.rx_freq, "rate": a.rate, "gain_db": a.gain, "drive": a.drive,
            "amp": a.amp, "tones": a.tone, "key_s": a.key, "key_start_sample": marks[0], "key_end_sample": marks[1],
            "samples": t.samples, "sequence_gaps": t.gaps, "clipped_samples": t.clipped,
            "key_reported_packets": t.key_active_seen, "unkey_confirmed": t.unkey_confirmed,
            "unkey_reason": t.unkey_reason, "cut_command": a.cut_command, **t.cut.system, "radio": radio}
    with open(a.out + ".json", "w") as f:
        json.dump(meta, f, indent=1)
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
