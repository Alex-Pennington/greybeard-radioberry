#!/usr/bin/env python3
"""Play prepared I/Q or audio files of up to one hour through the Radioberry into a dummy load.

Tested against a simulated radio only. Use, limits and first steps: docs/RB_PLAY.md.

Input: a 48 kHz mono PCM WAV file, sent as upper sideband, or a complex I/Q file with a JSON sidecar.
The file is streamed from disk. Packets follow the radio's own sample clock: one is sent for each one
received. "The notes" below are docs/RB_PLAY_NOTES.md on the branch pool/radioberry-player-1223-9c23.

The PA, tuner and filter bits cannot be set. A separate process resets the FPGA if this program dies,
stalls for 0.5 s or stays keyed past the end planned from the file's length.

Exit codes: 0 done, 1 interrupted, 2 refused, or a radio or file error, 3 key/PTT input active,
4 packet refused, 5 the cutoff fired or failed, 6 played with an underrun.
"""
import argparse
import datetime
import fcntl
import hashlib
import json
import math
import os
import platform
import queue
import select
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
import types
import wave

import numpy as np

import rb_rx
import rb_tx_load as tx
from rb_rx import EP2_PERIOD, SIZE, SYNC, KeyActive, RadioError, TransmitRefused

RATE = 48000
PACKET = 126                       # samples
BLOCK = 250 * PACKET               # samples read at a time, 0.66 s
READ_AHEAD = 6                     # blocks waiting in memory, 3.9 s
KEY_CEILING = 3700.0
MAX_DUTY = 0.9

# The transmit buffer in the FPGA (the notes): 4096 samples. At key-up it fills for 20 ms before the
# transmitter reads it. Overfilling makes it drop samples until 1024 are left, so stay well below full.
FPGA_BUFFER = 4096
PRETX = 960
LEAD = 58                          # packets of silence after key-up, 0.15 s: the key can act 0.1 s late
FILL = 15                          # then this many more in one burst, 39 ms
TAIL = 38                          # packets of silence after the file, 0.1 s, so its end is not cut off
PLAN = PRETX + FILL * PACKET       # samples the buffer should hold: 2850, 59 ms
LATE = 480                         # a packet is late when the buffer is 10 ms below the plan

# Real audio: flat within 0.1 dB from 300 to 3300 Hz, 6 dB down at 200 and 3400 Hz.
PASS = (200.0, 3400.0)
TAPS = 1023
FFT = 32768


class FileRefused(Exception):
    pass


class Interrupted(Exception):
    pass


class Stop:
    """Signals only set a flag, so that none can break into the unkeying."""
    signum = None

    def install(self):
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, _: setattr(self, "signum", n))

    def check(self):
        if self.signum:
            raise Interrupted(signal.Signals(self.signum).name)


def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds")


def peak_memory_mb():
    with open("/proc/self/status") as f:
        return round(next(int(x.split()[1]) for x in f if x.startswith("VmHWM")) / 1024, 1)


# ---- the file ----

def analytic(blocks):
    """Real blocks in, the analytic signal of the passband out (real part = the audio), same timing + 511."""
    n = np.arange(TAPS) - (TAPS - 1) / 2
    h = np.sinc((PASS[1] - PASS[0]) / RATE * n) * np.hamming(TAPS)
    h = 2 * h / h.sum() * np.exp(1j * np.pi * (PASS[0] + PASS[1]) / RATE * n)
    response, tail = np.fft.fft(h, FFT), np.zeros(TAPS - 1)

    def run(x):
        nonlocal tail
        x = np.concatenate([tail, x])
        tail = x[-(TAPS - 1):]
        return np.fft.ifft(np.fft.fft(x, FFT) * response)[TAPS - 1:len(x)]
    for b in blocks:
        yield run(b)
    yield run(np.zeros(TAPS - 1))


def wire(z, gain):
    """Transmit words of a packet's sample slots: 16-bit I and Q, big-endian, after two unused words.

    THE ONE PLACE WHERE THE SPECTRUM IS TURNED OVER. The radio mirrors what it transmits
    (docs/CHARACTERIZATION.md), so the conjugate goes out. Everything before this is the true signal.
    """
    z = z * gain
    if not np.abs(z).max() <= 1 + 1e-6:
        raise FileRefused("samples above full scale")
    a = np.zeros((len(z), 4), ">i2")
    a[:, 2] = np.rint(z.real * 32767)
    a[:, 3] = np.rint(z.imag * -32767)
    return a.tobytes()


class Source:
    """A file of samples, read in blocks. scan() must run before payloads()."""

    def __init__(self, path):
        self.path, self.name = path, os.path.basename(path)
        self.bytes_read = 0
        self.wav = path.lower().endswith(".wav")
        try:
            self.f = open(path, "rb")
            if self.wav:
                w = wave.open(self.f)
                if (w.getnchannels(), w.getframerate()) != (1, RATE) or w.getsampwidth() not in (2, 3, 4):
                    raise FileRefused("need mono PCM of 16, 24 or 32 bits at 48000 Hz")
                self.width, self.frames, self.data_at = w.getsampwidth(), w.getnframes(), self.f.tell()
                self.kind, self.samples = f"audio s{8 * self.width}", self.frames + TAPS - 1
            else:
                with open(path + ".json") as f:
                    side = json.load(f)
                self.kind = side.get("format")
                if side.get("rate") != RATE or self.kind not in ("ci16_le", "cf32_le"):
                    raise FileRefused("the sidecar must give rate 48000 and format ci16_le or cf32_le")
                if side.get("mirrored") is not False:
                    raise FileRefused('the sidecar must say "mirrored": false')
                self.width = 4 if self.kind == "ci16_le" else 8
                self.frames, rest = divmod(os.fstat(self.f.fileno()).st_size, self.width)
                if rest:
                    raise FileRefused("not a whole number of samples")
                self.data_at, self.samples = 0, self.frames
        except (OSError, EOFError, ValueError, AttributeError, wave.Error) as e:
            raise FileRefused(f"{self.name}: {e}") from e
        except FileRefused as e:
            raise FileRefused(f"{self.name}: {e}") from None
        self.stamp = self.now_stamp()
        self.seconds = self.samples / RATE

    def now_stamp(self):
        s = os.fstat(self.f.fileno())
        return s.st_size, s.st_mtime_ns

    def raw(self):
        self.f.seek(self.data_at)
        left = self.frames
        while left:
            n = min(left, BLOCK)
            b = self.f.read(n * self.width)
            if len(b) != n * self.width:
                raise FileRefused(f"{self.name}: shorter than its header says")
            self.bytes_read += len(b)
            left -= n
            if self.kind == "ci16_le":
                yield np.frombuffer(b, "<i2").astype(float).view(complex) / 32767
            elif self.kind == "cf32_le":
                yield np.frombuffer(b, "<c8").astype(complex)
            elif self.width == 3:
                a = np.zeros((n, 4), np.uint8)
                a[:, 1:] = np.frombuffer(b, np.uint8).reshape(-1, 3)
                yield a.view("<i4")[:, 0] / 2**31
            else:
                yield np.frombuffer(b, f"<i{self.width}") / 2 ** (8 * self.width - 1)

    def blocks(self):
        return analytic(self.raw()) if self.wav else self.raw()

    def scan(self, stop):
        """Read the whole file once: level and SHA-256."""
        began, peak, power, audio_power = time.monotonic(), 0.0, 0.0, 0.0
        self.f.seek(0)
        sha = hashlib.sha256()
        while b := self.f.read(1 << 20):
            sha.update(b)
            stop.check()

        def metered():
            nonlocal audio_power
            for b in self.raw():
                audio_power += float(np.vdot(b, b).real)
                yield b
        for z in analytic(metered()) if self.wav else self.raw():
            stop.check()
            m = float(np.abs(z).max())
            if not math.isfinite(m):
                raise FileRefused(f"{self.name}: has samples that are not numbers")
            peak = max(peak, m)
            power += float(np.vdot(z, z).real)
        if not peak:
            raise FileRefused(f"{self.name}: empty or silent")
        self.peak = peak
        self.report = {"file": self.name, "sha256": sha.hexdigest(), "kind": self.kind,
                       "file_seconds": round(self.seconds, 3), "file_samples": self.samples,
                       "file_peak": round(peak, 5), "file_rms": round(math.sqrt(power / self.samples), 5),
                       "scan_seconds": round(time.monotonic() - began, 2)}
        if self.wav:                # an analytic signal has twice the power of its real part
            loss = 10 * math.log10(2 * audio_power / power)
            if loss > 3:
                raise FileRefused(f"{self.name}: {loss:.0f} dB of the audio is outside the passband")
            self.report["passband_loss_db"] = round(loss, 2)

    def set_level(self, level):
        """level: the largest sample magnitude to send, or None to send the file as it is."""
        self.gain = level / self.peak if level else 1.0
        if self.peak * self.gain > 1 + 1e-6:
            raise FileRefused(f"{self.name}: would clip: its peak is {self.peak:.3f}; use --peak 1 or less")
        self.report["sent_peak"] = round(self.peak * self.gain, 5)

    def payloads(self):
        """The transmit words, in whole packets."""
        if self.now_stamp() != self.stamp:
            raise FileRefused(f"{self.name}: changed since it was checked")
        for z in self.blocks():
            yield wire(np.pad(z, (0, -len(z) % PACKET)), self.gain)


class Reader(threading.Thread):
    """Keeps a few blocks ready, so that a slow disk does not hold up the packets."""

    def __init__(self, source):
        super().__init__(daemon=True)
        self.source, self.q, self.quit = source, queue.Queue(READ_AHEAD), False

    def put(self, item):
        while not self.quit:
            try:
                return self.q.put(item, timeout=0.1)
            except queue.Full:
                pass

    def run(self):
        try:
            for b in self.source.payloads():
                self.put(b)
                if self.quit:
                    return
            self.put(None)
        except Exception as e:      # handed to the player, which raises it
            self.put(e)


# ---- the radio ----

def warm_up(port, freq, stop):
    """Issue 6: the first session after loading the driver ignores the level settings and transmits about
    20 dB too strong. So run one unkeyed session first. Raises if it did not complete."""
    class Null:
        def write(self, _):
            pass
    rx = rb_rx.Receiver(port, freq, RATE, -12)
    try:
        radio = rx.discover()
        try:
            rx.record(Null(), tx.QUIET)
        finally:
            rx.stop()
    finally:
        rx.sock.close()
    stop.check()
    if rx.samples < tx.QUIET * RATE:
        raise RadioError("the unkeyed session before key-up did not complete")
    return radio


class Cutoff:
    """The process of rb_tx_load.cutoff(), started before any thread and armed by the first beat."""

    def __init__(self, command, limit):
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
                    tx.cutoff(r, command, limit)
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

    def finish(self, unkeyed):
        """Release it if the radio is known to be unkeyed; otherwise the closed pipe makes it cut."""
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
            self.poll()
            time.sleep(0.01)
        if self.code == 0:
            self.state = "not needed" if self.state == "armed" else self.state
        else:
            self.state = "fired" if self.code == 9 else f"failed ({self.code})"


class Player(tx.LoadTest):
    """One transmission. Receive samples are not decoded: only their count matters here."""

    def __init__(self, a, stop):
        super().__init__(types.SimpleNamespace(port=a.port, rx_freq=a.tx_freq, tx_freq=a.tx_freq, rate=RATE,
                                               gain=-12, drive=a.drive, cut_command=a.cut_command))
        self.stop_flag = stop
        self.sock.setblocking(False)
        self.heads = [SYNC + bytes([c0 | 1]) + data for c0, data in self.live]
        self.clock = 0                      # samples the radio has clocked, by the packets received
        self.sent = self.file_packets = 0   # keyed packets
        self.silent = 0.0                   # samples lost inside the radio program without a gap
        self.skew = 0.0                     # samples of time spent with the buffer empty
        self.base = None                    # the usual (smallest) delay of a received packet, s
        self.window_min, self.window_end = math.inf, math.inf
        self.underruns = self.late = 0
        self.underrun_samples = 0.0
        self.dry = False
        self.lowest = float(PLAN)
        self.key_at = self.unkey_at = self.key_utc = self.stop_utc = self.unkey_utc = None

    now = staticmethod(time.monotonic)

    def receive(self, wait):
        """Every packet that is waiting; waits for the first one."""
        got = []
        if select.select([self.sock], [], [], wait)[0]:
            try:
                while len(got) < 1000:
                    got.append(self.sock.recv(2048))
            except BlockingIOError:
                pass
        return got

    def take(self, wait, keyed=True):
        """Receive, and advance the radio's clock. Sequence gaps are time that has passed too."""
        for p in self.receive(wait):
            if len(p) != SIZE or p[:4] != b"\xef\xfe\x01\x06":
                continue
            seq = int.from_bytes(p[4:8], "big")
            lost = 0 if self.expected is None else (seq - self.expected) % 2**32
            if lost:
                self.gaps += 1
                if lost >= 2**31:           # an old packet
                    continue
                self.missing += lost
                if lost * PACKET > RATE / 2:
                    raise RadioError(f"{lost} packets lost at once")
            if not keyed and any(p[f] & 0x85 in (1, 4, 5) for f in (11, 523)):
                raise KeyActive("the radio reports its key or PTT input active")
            self.expected = (seq + 1) % 2**32
            self.packets += 1
            self.clock += (lost + 1) * PACKET
            self.last_at = self.now()
        now = self.now()
        if now - self.last_at > 0.5:
            raise RadioError("no samples for 0.5 s")
        self.window_min = min(self.window_min, now - self.clock / RATE)
        if now >= self.window_end:
            # The Pi's clock drifts by at most 0.6 ms in this second. A larger step in the smallest delay
            # is samples lost before the radio program numbered them (the notes): 63 of them are 1.3 ms.
            step = self.window_min - self.base
            if abs(step) > 0.0007:
                self.silent = max(0.0, self.silent + step * RATE)
            self.base, self.window_min, self.window_end = self.window_min, math.inf, now + 1.0
        return now

    def quiet(self):
        """Receive only, before key-up: the stream must run at its proper rate."""
        self.last_at = self.now()
        while not self.packets:
            start = self.take(0.02, keyed=False)
            self.stop_flag.check()
        first = answered = self.packets
        while (now := self.take(0.02, keyed=False)) - start < tx.QUIET:
            self.stop_flag.check()
            while answered < self.packets:
                self.send_registers()
                answered += 1
        rate = (self.packets - first) * PACKET / (now - start)
        if not 0.9 * RATE < rate < 1.1 * RATE:
            raise RadioError(f"the radio sends {rate:.0f} samples per second, not {RATE}")
        self.base, self.window_min, self.window_end = self.window_min, math.inf, now + 1.0

    def send_payload(self, payload):
        k = self.tx_seq * 2 % len(self.heads)
        p = b"".join((b"\xef\xfe\x01\x02", self.tx_seq.to_bytes(4, "big"), self.heads[k], payload[:504],
                      self.heads[(k + 1) % len(self.heads)], payload[504:]))
        tx.check_keyed(p)
        self.sock.sendto(p, self.addr)
        self.tx_seq += 1
        self.sent += 1

    def payloads(self, reader):
        """What to send, packet by packet; None while the file reader has nothing ready."""
        silence = bytes(PACKET * 8)
        for _ in range(LEAD + FILL):
            yield silence
        while True:
            try:
                b = reader.q.get_nowait()
            except queue.Empty:
                yield None
                continue
            if b is None:
                break
            if isinstance(b, Exception):
                raise b
            for i in range(0, len(b), PACKET * 8):
                yield b[i:i + PACKET * 8]
                self.file_packets += 1
        for _ in range(TAIL):
            yield silence

    def level(self, now, used):
        """Samples left in the radio's buffer, as far as this side can tell."""
        waiting = max(0.0, now - self.clock / RATE - self.base) * RATE    # clocked, but not yet heard of
        return PRETX + self.sent * PACKET - used - waiting

    def keyed(self, reader, cut, limit):
        packets, clock0 = self.payloads(reader), self.clock
        self.key_at = last_sent = next_beat = self.now()
        next_poll = self.key_at + 1
        self.key_utc = utc()
        while True:
            now = self.take(0.02)
            self.stop_flag.check()
            if now - self.key_at > limit:
                raise RadioError("still keyed past the planned end")
            if now >= next_beat:
                cut.beat()
                next_beat = now + 0.02
            if now >= next_poll:
                if not cut.poll():
                    raise RadioError("the cutoff process is gone or stopped")
                next_poll = now + 1
            used = self.clock - clock0 + self.silent - self.skew
            level = self.level(now, used)
            filled = self.sent >= LEAD + FILL
            if filled:
                self.lowest = min(self.lowest, level)
            if level < 0:
                # The radio repeated its last sample meanwhile. Do not send that time again in a burst.
                self.skew -= level
                used += level
                if filled:
                    self.underruns += not self.dry
                    self.underrun_samples -= level
                    self.dry = True
            before = self.sent
            while self.sent * PACKET < used + (FILL * PACKET if self.sent >= LEAD else 0):
                payload = next(packets, b"")
                if payload == b"":
                    return
                if payload is None:
                    break
                self.send_payload(payload)
                self.dry, last_sent = False, now
            if filled and PLAN - level > LATE:
                self.late += self.sent - before
            if now - last_sent > 0.5:
                raise RadioError("the file reader stalled for 0.5 s")

    def unkey(self):
        """Send unkeyed packets for 0.5 s: the radio program repeats its key state every 0.1 s.
        True if the radio was still there at the end, so that they were received."""
        start, heard = self.now(), 0
        while (now := self.now()) - start < tx.QUIET:
            try:
                self.send_registers()
                if self.unkey_at is None:
                    self.unkey_at, self.unkey_utc = now, utc()
                got = len(self.receive(EP2_PERIOD))
                if now - start > tx.QUIET / 2:
                    heard += got
                os.write(self.beats, b"k")
            except OSError:
                pass
        return heard > 0

    def play(self, source, planned):
        limit = planned * 1.001 + 1
        cut = Cutoff(self.a.cut_command, limit + tx.QUIET + 1.5)
        self.beats = cut.w
        self.cut, unkeyed = cut, True
        self.reader = reader = Reader(source)
        try:
            reader.start()
            end = time.monotonic() + 30
            while not reader.q.full() and reader.is_alive():
                self.stop_flag.check()
                if time.monotonic() > end:
                    raise RadioError("the file reader is too slow")
                time.sleep(0.01)
            for _ in range(4):
                self.send_registers()
                time.sleep(0.005)
            self.send(rb_rx.START)
            try:
                self.quiet()
                cut.beat()
                unkeyed = False
                try:
                    self.keyed(reader, cut, limit)
                finally:
                    self.stop_utc = utc()
                    unkeyed = self.unkey()
            finally:
                self.stop()
        finally:
            reader.quit = True
            cut.finish(unkeyed)
            reader.join(5)

    def figures(self):
        keyed = self.unkey_at - self.key_at if self.unkey_at and self.key_at else 0
        return {"key_utc": self.key_utc, "stop_utc": self.stop_utc, "unkey_utc": self.unkey_utc,
                "keyed_seconds": round(keyed, 3), "underruns": self.underruns,
                "underrun_samples": round(self.underrun_samples), "late_packets": self.late,
                "sequence_gaps": self.gaps, "missing_packets": self.missing,
                "silent_loss_samples": round(self.silent), "lowest_buffer_ms": round(self.lowest / RATE * 1000, 1),
                "cutoff": self.cut.state}


# ---- limits between transmissions ----

class Rest:
    """The rest period, kept in a file so that it also holds between runs. Its lock keeps out a second player."""

    def __init__(self, path, duty):
        self.duty = duty
        self.f = open(path, "a+")
        try:
            fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RadioError("another rb_play is running") from None
        with open("/proc/sys/kernel/random/boot_id") as f:
            self.boot = f.read().strip()

    @staticmethod
    def now():
        return time.clock_gettime(time.CLOCK_BOOTTIME)

    def seconds_left(self):
        self.f.seek(0)
        text = self.f.read()
        if not text:
            return 0.0
        try:
            s = json.loads(text)
            # After a restart only the time since the start is known to be rest.
            return max(0.0, (s["until"] if s["boot"] == self.boot else s["rest"]) - self.now())
        except (ValueError, KeyError, TypeError) as e:
            raise RadioError(f"cannot read {self.f.name}; delete it after a rest") from e

    def book(self, keyed, ahead=0.0):
        """Rest for a transmission of this length, which ends in `ahead` seconds."""
        rest = keyed * (1 / self.duty - 1)
        self.f.seek(0)
        self.f.truncate()
        json.dump({"boot": self.boot, "until": self.now() + ahead + rest, "rest": rest}, self.f)
        self.f.flush()
        os.fsync(self.f.fileno())

    def wait(self, stop):
        if left := self.seconds_left():
            print(f"rb_play: resting {left:.0f} s (duty limit)", file=sys.stderr, flush=True)
        while self.seconds_left() > 0:
            stop.check()
            time.sleep(0.05)


def check_cut_command(command):
    """Refuse to start if the cutoff could not work. Does not run the command."""
    words = shlex.split(command)
    if not words or not shutil.which(words[0]):
        raise RadioError(f"cutoff command not found: {command}")
    if words[:2] == ["sudo", "-n"]:
        if subprocess.run(["sudo", "-n", "-l", *words[2:]], capture_output=True).returncode:
            raise RadioError(f"no permission to run the cutoff command: {command}")


def write_log(path, record):
    with open(path + ".tmp", "w") as f:
        json.dump(record, f, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)


def planned_seconds(source):
    return math.ceil(source.samples / PACKET) * EP2_PERIOD + (LEAD + TAIL) * EP2_PERIOD


def transmit(a, source, rest, stop):
    """Rest, warm up, play one file and log it. Returns the exit code."""
    planned = planned_seconds(source)
    record = {**source.report, "drive": a.drive, "planned_key_seconds": round(planned, 3), "duty_limit": a.duty,
              "cutoff": "not armed", "result": "started: no end was recorded"}
    path = os.path.join(a.log_dir, f"rb_play_{datetime.datetime.now(datetime.timezone.utc):%Y%m%dT%H%M%S_%f}.json")
    result, code, player = "ok", 0, None
    cpu = began = None
    try:
        rest.wait(stop)
        record["radio"] = warm_up(a.port, a.tx_freq, stop)
        write_log(path, {**record, "cutoff": "to be armed at key-up"})
        player = Player(a, stop)
        rest.book(planned, planned)
        source.bytes_read, cpu, began = 0, time.process_time(), time.monotonic()
        player.play(source, planned)
        if player.underruns:
            result, code = f"{player.underruns} underrun(s)", 6
    except Interrupted as e:
        result, code = f"interrupted by {e}", 1
    except KeyActive as e:
        result, code = str(e), 3
    except TransmitRefused as e:
        result, code = f"packet refused: {e}", 4
    except (RadioError, FileRefused, OSError) as e:
        result, code = str(e), 2
    except Exception as e:          # a fault in this program; the radio is unkeyed by now
        result, code = f"program fault: {e!r}", 2
    if player and hasattr(player, "cut"):
        record.update(player.figures())
        record["samples_sent"] = min(player.file_packets * PACKET, source.samples)
        ran = time.monotonic() - began
        record["cpu_seconds_per_second"] = round((time.process_time() - cpu) / ran, 4)
        record["file_bytes_read"] = source.bytes_read
        if record["cutoff"] not in ("not needed", "not armed"):
            result, code = f"cutoff {record['cutoff']}: {result}", 5
        rest.book(record["keyed_seconds"] if player.unkey_at or not player.key_at else planned)
    if player:
        player.sock.close()
    record.update(result=result, exit_code=code, peak_memory_mb=peak_memory_mb(),
                  python=platform.python_version(), numpy=np.__version__)
    write_log(path, record)
    print(json.dumps(record), flush=True)
    if code:
        print(f"rb_play: {result}", file=sys.stderr)
    return code


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("files", nargs="+", help="WAV (48 kHz mono), or I/Q with a sidecar FILE.json")
    p.add_argument("--check", action="store_true", help="only read the files and print their levels; no radio")
    p.add_argument("--dummy-load-confirmed", action="store_true", help="required: load on RF-OUT, no antenna")
    p.add_argument("--tx-freq", type=int, help="Hz")
    p.add_argument("--drive", type=int, default=0, help="0 to 255; the radio uses the top 4 bits; 0 still transmits")
    p.add_argument("--peak", type=float, help="scale each file to this largest magnitude, up to 1; default: as it is")
    p.add_argument("--max-key-seconds", type=float, default=60, help="refuse longer files (default 60, at most 3700)")
    p.add_argument("--duty", type=float, default=0.5, help="largest keyed share of the time (default 0.5, at most 0.9)")
    p.add_argument("--log-dir", default=".")
    p.add_argument("--state", default=os.path.expanduser("~/.rb_play_rest.json"), help="file that keeps the rest period")
    p.add_argument("--port", type=int, default=1024)
    p.add_argument("--cut-command", default=tx.CUT)
    a = p.parse_args()
    if a.peak is not None and not 0 < a.peak <= 1:
        p.error("--peak must be above 0 and at most 1")
    if not a.check:
        if not a.dummy_load_confirmed:
            p.error("--dummy-load-confirmed is required")
        if a.tx_freq is None:
            p.error("--tx-freq is required")
        if not 0 < a.max_key_seconds <= KEY_CEILING:
            p.error(f"--max-key-seconds must be at most {KEY_CEILING:.0f}")
        if not 0 < a.duty <= MAX_DUTY:
            p.error(f"--duty must be above 0 and at most {MAX_DUTY}")
        try:
            tx.check_request(a.tx_freq, a.drive, a.peak or 1, [0.0], 1)
        except ValueError as e:
            p.error(str(e))
    stop = Stop()
    stop.install()
    try:
        sources = [Source(f) for f in a.files]
        for s in sources:
            if not a.check and planned_seconds(s) > a.max_key_seconds:
                raise FileRefused(f"{s.name}: needs {planned_seconds(s):.1f} s keyed; "
                                  f"--max-key-seconds is {a.max_key_seconds:.0f}")
            s.scan(stop)
            s.set_level(a.peak)
            if a.check:
                print(json.dumps({**s.report, "peak_memory_mb": peak_memory_mb()}))
        if a.check:
            return 0
        check_cut_command(a.cut_command)
        rest = Rest(a.state, a.duty)
        for s in sources:
            if code := transmit(a, s, rest, stop):
                return code
    except Interrupted as e:
        print(f"rb_play: interrupted by {e}", file=sys.stderr)
        return 1
    except (FileRefused, RadioError, OSError) as e:
        print(f"rb_play: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
