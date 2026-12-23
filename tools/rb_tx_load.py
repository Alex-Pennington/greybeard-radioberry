#!/usr/bin/env python3
"""Short transmit test tones into a dummy load, recording what the receiver hears meanwhile.

For the bare Radioberry only: a 50 ohm load on RF-OUT, no antenna and no amplifier connected.
Keys for at most 5 s, then unkeys and stops. The PA and tuner bits cannot be set.

The host program repeats the key command until told otherwise, even if this tool has died. So a
separate process resets the FPGA if this tool dies, stalls for 0.5 s, or stays keyed too long.

Exit codes: 0 done, 1 interrupted, 2 refused or a radio error, 5 the cutoff fired or failed.
"""
import argparse
import datetime
import json
import os
import select
import shlex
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


def say(text):
    """A line on the terminal, if it takes one now: a blocked terminal must not hold up the caller."""
    try:
        if select.select([], [2], [], 0)[1]:
            os.write(2, (text + "\n").encode())
    except (OSError, ValueError):
        pass


def cut_mark(port):
    """This file exists from the first cut until the operator says that the radio was restarted. It is in
    memory: it works with a hung SD card, and is gone after a restart of the Pi, which reloads the FPGA too."""
    return f"/dev/shm/rb_cut.{port}"


def check_not_cut(port, restarted):
    path = cut_mark(port)
    if restarted and os.path.exists(path):
        os.unlink(path)
    if os.path.exists(path):
        raise RadioError("the cutoff has reset the FPGA, so the next power is unknown. Restart the driver and the radio "
                         "program, then add --restarted-after-cut")


def report_cut(text, mark=None, log=None):
    """Tell the terminal and these two files. Nothing here may stop the cutoff."""
    line = f"{utc()} {text}"
    say("rb cutoff: " + line)

    def write(path):
        try:
            with open(path, "a") as f:
                f.write(line + "\n")
        except OSError:
            pass
    if mark:
        write(mark)
    if log:
        try:                        # in a thread, because writing to a hung SD card never returns
            t = threading.Thread(target=write, args=(log,), daemon=True)
            t.start()
            t.join(0.5)
        except RuntimeError:
            pass


def cut(command, port, log):
    """Run the cut command again and again until it succeeds. The radio may be keyed: never give up."""
    files = cut_mark(port), log
    report_cut("cutting: resetting the FPGA", *files)
    running, n = [], 0
    while True:
        n += 1
        why = None
        try:
            running.append(subprocess.Popen(shlex.split(command), stdin=subprocess.DEVNULL,
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
            end = time.monotonic() + CUT_TRY
            while why is None:
                codes = [p.poll() for p in running]         # a slow earlier try may still succeed
                if 0 in codes:
                    report_cut(f"the cut command succeeded, try {n}", *files)
                    os._exit(CUT_DONE)
                if codes[-1] is not None:
                    why = f"exit code {codes[-1]}"
                elif time.monotonic() > end:
                    why = f"no end within {CUT_TRY:.0f} s"
                    running[-1].kill()      # not allowed for sudo, which runs as root; so do not wait for it
                time.sleep(0.01)
        except Exception as e:
            why = why or repr(e)
        running = [p for p in running if p.returncode is None]
        report_cut(f"THE CUT COMMAND FAILED, try {n} ({why}). THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER. "
                   "Trying again", *(files if n <= 20 or n % 100 == 0 else ()))
        time.sleep(CUT_PAUSE)


def cutoff(fd, command, limit, port, log):
    """The second process. Heartbeats arrive on fd; 'd' means safely unkeyed. Anything else cuts."""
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
    except Exception as e:          # whatever is wrong here, cut
        say(f"rb cutoff: {e!r}")
    cut(command, port, log)


class Cutoff:
    """Starts cutoff() in its own process. Make it before any thread; the first beat arms it."""

    def __init__(self, command, limit, port, log):
        r, self.w = os.pipe()
        signals = {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
        old = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        self.pid = os.fork()
        if self.pid == 0:
            try:
                os.close(self.w)
                os.setsid()
                for s in signals:
                    signal.signal(s, signal.SIG_IGN)
                signal.pthread_sigmask(signal.SIG_SETMASK, old)
                if os.read(r, 1) not in (b"", b"d"):
                    cutoff(r, command, limit, port, log)
                os._exit(0)
            finally:
                os._exit(10)
        signal.pthread_sigmask(signal.SIG_SETMASK, old)
        os.close(r)
        os.set_blocking(self.w, False)      # a stopped cutoff must not block the player while keyed
        self.code = None
        self.state = "not armed"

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
            self.state = "armed"
        except OSError as e:
            raise RadioError("the cutoff process is gone") from e

    def finish(self, unkeyed, meanwhile):
        """Release it if the radio is known to be unkeyed; otherwise the closed pipe makes it cut.
        Calls meanwhile() again and again while it waits. Only a cut command that succeeded counts as fired."""
        if unkeyed:
            try:
                os.write(self.w, b"d")
            except OSError:
                pass
        os.close(self.w)
        if self.poll() is False and self.code is None:
            os.kill(self.pid, signal.SIGCONT)
        end = time.monotonic() + 10
        while self.code is None and time.monotonic() < end:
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
        self.cut = self.unkey_at = self.unkey_utc = self.samples_after_cut = None

    now = staticmethod(time.monotonic)

    def receive(self, wait):
        """Every packet that is waiting; waits for the first one."""
        got = []
        while len(got) < 1000 and select.select([self.sock], [], [], wait)[0]:
            got.append(self.sock.recv(2048))
            wait = 0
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
        if len(p) == SIZE and (p[11] | p[523]) & 1:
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
                last_data = now
            elif now - last_data > 1.0:
                raise RadioError("no samples for 1 s")

    def unkey(self):
        """Send unkeyed packets for 0.5 s: the radio program repeats its key state every 0.1 s.
        True if the radio was still there at the end, so that they were received."""
        start, heard = self.now(), 0
        while (now := self.now()) - start < QUIET:
            try:
                self.send_registers()
                if self.unkey_at is None:
                    self.unkey_at, self.unkey_utc = now, utc()
                got = self.receive(EP2_PERIOD)
                if now - start > QUIET / 2:
                    heard += len(got)
                os.write(self.cut.w, b"k")
                for p in got:
                    self.keep(p)
            except (OSError, KeyActive):    # nothing may break into the unkeying
                pass
        return heard > 0

    def ask_unkeyed(self):
        """One more unkeyed packet, while the cutoff works."""
        try:
            self.send_registers()
        except OSError:
            pass
        time.sleep(EP2_PERIOD)

    def look_after_cut(self):
        """The cut command's exit code does not prove that the radio stopped. See if its samples did."""
        seen, start = set(), time.monotonic()
        while (now := time.monotonic()) - start < 1:
            try:
                got = self.receive(0.05)
            except OSError:                 # the radio program is gone
                time.sleep(0.05)
                continue
            if now - start > 0.3:           # after what was still waiting in the socket
                seen.update(p[i:i + 6] for p in got if p[:4] == b"\xef\xfe\x01\x06" for i in range(16, 520, 8))
        self.samples_after_cut = "STILL ARRIVING" if len(seen) > 1 else "constant" if seen else "stopped"

    def finish(self, unkeyed):
        """End the cutoff's work, and look at the radio if it had to cut."""
        self.cut.finish(unkeyed, self.ask_unkeyed)
        if self.cut.used():
            self.look_after_cut()

    def cut_report(self):
        """The two facts about a cut, apart from each other."""
        text = f"cutoff {self.cut.state}; samples from the radio: {self.samples_after_cut}"
        if self.cut.state != "fired" or self.samples_after_cut == "STILL ARRIVING":
            text += ". THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER"
        return text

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
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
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
        check_not_cut(a.port, a.restarted_after_cut)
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
    if t and t.cut and t.cut.used():
        print(f"rb_tx_load: {t.cut_report()}", file=sys.stderr)
        code = 5
    if code:
        return code
    meta = {"tx_freq": a.tx_freq, "freq_hz": a.rx_freq, "rate": a.rate, "gain_db": a.gain, "drive": a.drive,
            "amp": a.amp, "tones": a.tone, "key_s": a.key, "key_start_sample": marks[0], "key_end_sample": marks[1],
            "samples": t.samples, "sequence_gaps": t.gaps, "clipped_samples": t.clipped,
            "key_reported_packets": t.key_active_seen, "radio": radio}
    with open(a.out + ".json", "w") as f:
        json.dump(meta, f, indent=1)
    print(json.dumps(meta))
    return 0


if __name__ == "__main__":
    sys.exit(main())
