#!/usr/bin/env python3
"""Continuous receive recorder: I/Q, and upper-sideband audio, in rolling files. Receive only.

  SDR-PROGRAM | rx_record.py --source stdin --rate 192000 --format cs16 --out-dir DIR
  rx_record.py --source radioberry --freq 10000000 --out-dir DIR --audio --audio-gain-db 45

Use, file format and limits: docs/RX_RECORD.md.

One thread reads the source and time-stamps the samples. The main thread filters and writes them.
A queue between the two rides out a slow disk.

Exit codes: 0 done, input ended or stopped by a signal; 2 bad arguments or the source failed;
3 key/PTT input active; 4 packet refused; 5 disk.
"""
import argparse
import ctypes
import datetime
import hashlib
import json
import math
import os
import queue
import resource
import select
import signal
import struct
import sys
import tempfile
import threading
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import rb_rx  # noqa: E402

# name: (NumPy type of I and of Q, value of zero, full scale, lowest value, highest value)
FORMATS = {
    "cu8": ("u1", 127.5, 127.5, 0, 255),
    "cs8": ("i1", 0, 2**7, -2**7, 2**7 - 1),
    "cs16": ("<i2", 0, 2**15, -2**15, 2**15 - 1),
    "cs24_32": ("<i4", 0, 2**23, -2**23, 2**23 - 1),     # 24-bit samples in 32-bit words, as rb_rx.py writes
    "cs32": ("<i4", 0, 2**31, -2**31, 2**31 - 1),
    "cf32": ("<f4", 0, 1, -1, 1),
}
AUDIO_RATE = 48000
BLOCKS_PER_SECOND = 20
MAX_FILL_SECONDS = 60         # a longer gap is reported but not filled with zeros
MAX_GAPS_LISTED = 1000        # per file
SETTLE_SECONDS = 5            # samples that waited in the radio at the start would spoil the drift
LIVE_BUFFER_SECONDS = 2
STATUS_SECONDS = 60


class Drain(threading.Thread):
    """Writes to a pipe from its own thread. put() never waits: what the reader does not take is dropped."""

    def __init__(self, fd, limit):
        super().__init__(daemon=True)
        self.fd, self.queue = fd, queue.Queue(limit)
        self.offered = self.delivered = self.refused = self.failed = 0
        self.broken = False
        os.set_blocking(fd, True)
        self.start()

    def put(self, data, count=1):
        self.offered += count
        try:
            if self.broken:
                raise queue.Full
            self.queue.put_nowait((data, count))
        except queue.Full:
            self.refused += count

    def run(self):
        while True:
            data, count = self.queue.get()
            if data is None:
                return
            try:
                if self.broken:
                    raise BrokenPipeError
                while data:
                    data = data[os.write(self.fd, data):]
                self.delivered += count
            except OSError:
                self.broken = True
                self.failed += count

    def dropped(self):
        return self.refused + self.failed

    def close(self, seconds):
        """Give the reader this long to take the rest; return the count it never took."""
        try:
            self.queue.put((None, 0), timeout=seconds)
            self.join(seconds)
        except queue.Full:
            pass
        return self.offered - self.delivered


class Stop:
    """Set why to end the run: the source stops, and what it already gave is still written."""
    why = None


# Sources. A source has rate, format, mirrored, live, info (for the sidecar) and run(emit, stop).
# run() calls emit(samples, lost, cause) until stop.why is set or the input ends. samples is an (n, 2)
# array of the format's type; lost is the number of samples missing just before it, None if unknown.
# live: the source cannot wait, so if the recorder falls behind, samples are dropped and reported.

class Stdin:
    live = False

    def __init__(self, rate, fmt, fd=0):
        self.rate, self.format, self.mirrored, self.fd = rate, fmt, False, fd
        self.info = {"type": "stdin"}

    def run(self, emit, stop):
        dtype = np.dtype(FORMATS[self.format][0])
        frame = 2 * dtype.itemsize
        want = max(1, self.rate // BLOCKS_PER_SECOND) * frame
        held, ended = bytearray(), False
        while not ended and not stop.why:
            if not select.select([self.fd], [], [], 0.2)[0]:
                continue
            got = os.read(self.fd, want - len(held))
            held += got
            ended = not got
            if len(held) == want:
                emit(np.frombuffer(bytes(held), dtype).reshape(-1, 2))
                held.clear()
        whole = len(held) // frame * frame
        if whole:
            emit(np.frombuffer(bytes(held[:whole]), dtype).reshape(-1, 2))
        self.info["odd_bytes_at_end"] = len(held) - whole


class Radioberry:
    """Uses rb_rx.Receiver for everything, so every packet passes its transmit check."""
    live = True
    format = "cs24_32"
    mirrored = True

    def __init__(self, rate, freq, gain, port=1024):
        self.rate, self.settings = rate, (port, freq, rate, gain)
        self.info = {"type": "radioberry", "freq_hz": freq, "gain_db": gain}

    def session(self, write, seconds):
        rx = rb_rx.Receiver(*self.settings)
        try:
            self.info["radio"] = rx.discover()
            try:
                rx.record(write(rx), seconds)
            finally:
                rx.stop()
        finally:
            rx.sock.close()

    def run(self, emit, stop):
        class Ignore:
            def __init__(self, rx):
                pass

            def write(self, data):
                pass

        class Stopped(Exception):
            pass

        class Batch:
            def __init__(self, rx):
                self.rx, self.held, self.lost = rx, [], 0
                self.gaps = self.missing = 0
                batches.append(self)

            def write(self, data):
                if self.rx.gaps != self.gaps:
                    self.send()
                    missing = self.rx.missing - self.missing
                    self.lost = missing * 126 if missing else None     # None: the numbers went back
                    self.gaps, self.missing = self.rx.gaps, self.rx.missing
                self.held.append(data)
                if len(self.held) * 126 * BLOCKS_PER_SECOND >= self.rx.rate:
                    self.send()
                if stop.why:
                    raise Stopped

            def send(self):
                if self.held:
                    emit(np.frombuffer(b"".join(self.held), "<i4").reshape(-1, 2), self.lost, "packets lost")
                    self.held, self.lost = [], 0

        batches = []
        # The first session after the driver loads ignores the gain: docs/CHARACTERIZATION.md.
        self.session(Ignore, 0.3)
        try:
            self.session(Batch, math.inf)
        except Stopped:
            pass
        finally:
            for b in batches:
                b.send()


class Synthetic:
    """A tone, or with tone_hz None a count: I and Q are the low and high 16 bits of the sample number."""
    live = False
    format = "cs16"

    def __init__(self, rate, tone_hz=None, seconds=math.inf, gaps=(), pace=True, mirrored=False):
        self.rate, self.tone, self.total = rate, tone_hz, seconds * rate
        self.gaps, self.pace, self.mirrored = sorted(gaps), pace, mirrored       # gaps: (sample, length)
        self.info = {"type": "synthetic", "tone_hz": tone_hz}

    def samples(self, first, end):
        n = np.arange(first, end)
        if self.tone is None:
            return np.stack([n & 0xFFFF, n >> 16 & 0xFFFF], axis=1).astype("<u2").view("<i2")
        z = 8192 * np.exp(2j * np.pi * (n * self.tone % self.rate) / self.rate)
        return np.stack([z.real, -z.imag if self.mirrored else z.imag], axis=1).round().astype("<i2")

    def run(self, emit, stop):
        start, n, lost, gaps = time.monotonic(), 0, 0, list(self.gaps)
        while n < self.total and not stop.why:
            if gaps and n == gaps[0][0]:
                lost = gaps.pop(0)[1]
                n += lost
            end = int(min(n + self.rate // BLOCKS_PER_SECOND, self.total, gaps[0][0] if gaps else math.inf))
            if self.pace:
                time.sleep(max(0, start + end / self.rate - time.monotonic()))
            emit(self.samples(n, end), lost, "injected")
            n, lost = end, 0


class Feed(threading.Thread):
    """Runs the source and queues (samples, lost, cause, wall clock, monotonic clock); None ends it."""

    def __init__(self, source, stop, seconds):
        super().__init__(daemon=True)
        self.source, self.stop = source, stop
        self.queue = queue.Queue(max(2, int(seconds * BLOCKS_PER_SECOND)))
        self.lost, self.cause = 0, None
        self.held_back = 0.0                   # seconds the input had to wait for the recorder
        self.error = None

    def emit(self, samples, lost=0, cause=None):
        if lost != 0:
            self.lost = None if lost is None or self.lost is None else self.lost + lost
            self.cause = self.cause or cause
        item = (samples, self.lost, self.cause, time.time(), time.monotonic())
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            if self.source.live:
                self.lost = None if self.lost is None else self.lost + len(samples)
                self.cause = "recorder too slow"
                return
            self.queue.put(item)
            self.held_back += time.monotonic() - item[4]
        self.lost, self.cause = 0, None

    def run(self):
        try:
            self.source.run(self.emit, self.stop)
        except Exception as e:                 # reported by the main thread
            self.error = e
        if self.lost != 0:
            empty = np.empty((0, 2), FORMATS[self.source.format][0])
            self.queue.put((empty, self.lost, self.cause, time.time(), time.monotonic()))
        self.queue.put(None)


class UpperSideband:
    """I/Q in, 48 kHz audio of the upper sideband at offset_hz out: (n, 1) arrays of int16.

    One linear-phase filter, flat from 200 to 3400 Hz and stopped below 0 and above 3600 Hz, run by
    overlap-save FFT. Blocks have a fixed length whatever feed() is given, so the output does not depend on
    how the input was cut. The delay is taken out: audio sample k is at I/Q sample k * (rate / 48000).
    """
    EDGES = (100.0, 3500.0)    # -6 dB
    SPAN = 1200                # filter length less one, in audio samples
    FFT = 4800                 # in audio samples

    def __init__(self, rate, offset_hz, gain_db):
        self.m, self.offset = rate // AUDIO_RATE, offset_hz
        taps = self.SPAN * self.m + 1
        n = np.arange(taps) - taps // 2
        low, high = self.EDGES
        h = np.sinc((high - low) / rate * n) * np.kaiser(taps, 7.86)       # 80 dB
        h = h / h.sum() * np.exp(2j * np.pi * (offset_hz + (low + high) / 2) / rate * n)
        self.h = np.fft.fft(h, self.FFT * self.m) / self.m
        self.held = np.zeros(taps // 2, complex)
        self.scale = 10 ** (gain_db / 20) * 32768
        self.fed = self.made = self.clipped = 0

    def feed(self, z):
        self.fed += len(z)
        return self._run(z)

    def _run(self, z):
        self.held = np.concatenate([self.held, z])
        out = [np.empty((0, 1), "<i2")]
        while len(self.held) >= self.FFT * self.m:
            f = np.fft.fft(self.held[:self.FFT * self.m]) * self.h
            y = np.fft.ifft(f.reshape(self.m, self.FFT).sum(axis=0))[self.SPAN:]      # decimated by m
            self.held = self.held[len(y) * self.m:]
            k = np.arange(self.made, self.made + len(y)) * self.offset % AUDIO_RATE
            a = np.round((y * np.exp(-2j * np.pi / AUDIO_RATE * k)).real * self.scale)
            self.made += len(y)
            self.clipped += int(((a > 32767) | (a < -32768)).sum())
            out.append(np.clip(a, -32768, 32767).astype("<i2").reshape(-1, 1))
        return np.concatenate(out)

    def flush(self):
        """The audio still in the filter, up to the last I/Q sample."""
        before, end = self.made, -(-self.fed // self.m)
        out = [np.empty((0, 1), "<i2")]
        while self.made < end:
            out.append(self._run(np.zeros((self.FFT - self.SPAN) * self.m, complex)))
        return np.concatenate(out)[:max(0, end - before)]


def to_complex(samples, fmt, mirrored):
    _, zero, full, _, _ = FORMATS[fmt]
    x = (samples.astype(float) - zero) / full
    if fmt == "cf32":
        x = np.nan_to_num(x, posinf=0, neginf=0)
    if mirrored:
        x[:, 1] *= -1
    return x.view(complex).ravel()


def clock_synchronised():
    """The kernel's own flag, set by any NTP program; None if it cannot be read."""
    try:
        state = ctypes.CDLL(None).adjtimex(ctypes.create_string_buffer(512))     # modes 0: read only
    except (OSError, AttributeError):
        return None
    return None if state < 0 else state != 5                                     # 5: TIME_ERROR


class Clock:
    """Relates the sample count to the system clock, from the time each block arrived."""

    def __init__(self, rate):
        self.rate, self.end, self.start, self.anchor = rate, 0, None, None

    def mark(self, end, wall, mono):
        self.end, self.wall, self.mono = end, wall, mono
        if self.start is None:
            self.start = (wall - end / self.rate, mono)
        if self.anchor is None and mono - self.start[1] >= SETTLE_SECONDS:
            self.anchor = (end, wall, mono)

    def utc(self, index):
        return utc(self.wall - (self.end - index) / self.rate)

    def report(self):
        r = {"synchronised": clock_synchronised(), "measured_over_s": 0}
        if self.anchor and self.mono > self.anchor[2]:
            end, wall, mono = self.anchor
            over = self.mono - mono
            drift = (self.end - end) / self.rate - over
            r.update(measured_over_s=round(over, 3), drift_s=round(drift, 4), drift_ppm=round(drift / over * 1e6, 2),
                     clock_steps_s=round(self.wall - wall - over, 4))
        return r


def utc(seconds):
    return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat(timespec="microseconds")


def free_bytes(directory):
    s = os.statvfs(directory)
    return s.f_bavail * s.f_frsize


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_json(path, value):
    with open(path + ".part", "w") as f:
        json.dump(value, f, indent=1)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.rename(path + ".part", path)
    sync_directory(os.path.dirname(path))


def wav_header(samples):
    size = samples * 2
    return (b"RIFF" + struct.pack("<I", 36 + size) + b"WAVEfmt "
            + struct.pack("<IHHIIHH", 16, 1, 1, AUDIO_RATE, AUDIO_RATE * 2, 2, 16) + b"data" + struct.pack("<I", size))


class Rolling:
    """Cuts one stream into files of size samples. A file is complete when its .json exists."""

    def __init__(self, base, extension, size, fmt, info, start_utc, header=None):
        self.base, self.extension, self.size, self.info = base, extension, size, info
        self.start_utc, self.header = start_utc, header
        self.low, self.high = FORMATS[fmt][3:]
        self.position = self.number = 0        # samples and files so far
        self.gaps = []                         # (position, samples lost or None, samples filled, cause)
        self.clipped = 0
        self.fd = None

    def write(self, samples):
        while len(samples):
            if self.fd is None:
                self.open()
            piece = samples[:self.size - self.count]
            self.append(piece)
            samples = samples[len(piece):]
            if self.count == self.size:
                self.finish()

    def open(self):
        self.path = f"{self.base}-{self.number:05d}{self.extension}"
        if os.path.exists(self.path):
            raise FileExistsError(f"{self.path} exists")
        self.fd = os.open(self.path + ".part", os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o644)
        self.first, self.count, self.file_clipped = self.position, 0, 0
        self.began, self.hash, self.bytes, self.pushed = self.start_utc(self.first), hashlib.sha256(), 0, 0
        if self.header:
            self.put(self.header(self.size))

    def put(self, data):
        rest = memoryview(data)
        try:
            while rest:
                rest = rest[os.write(self.fd, rest):]
        except OSError:                        # keep whole blocks only, all of them in the hash
            os.ftruncate(self.fd, self.bytes)
            raise
        self.hash.update(data)
        self.bytes += len(data)

    def append(self, piece):
        self.put(piece.tobytes())
        self.count += len(piece)
        self.position += len(piece)
        if not (piece.min() > self.low and piece.max() < self.high):
            n = int(((piece <= self.low) | (piece >= self.high)).any(axis=1).sum())
            self.file_clipped += n
            self.clipped += n
        if self.bytes - self.pushed >= 4 << 20:            # start writing now, so that fsync is short later
            os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_DONTNEED)
            self.pushed = self.bytes

    def take_gaps(self, last):
        """The gaps in this file; one that crosses the boundary is cut there."""
        end, mine, later = self.first + self.count, [], []
        for gap in self.gaps:
            at, lost, filled, cause = gap
            a, b = max(at, self.first), min(at + filled, end)
            if b > a or (not filled and (at < end or last)):
                mine.append({"sample": a, "file_sample": a - self.first, "length": b - a if filled else lost,
                             "zero_filled": bool(filled), "cause": cause})
            if at >= end or at + filled > end:
                later.append(gap)
        self.gaps = later
        return mine

    def finish(self, last=False):
        """Complete the current file, if there is one."""
        if self.fd is None:
            return
        fd, self.fd = self.fd, None
        try:
            digest = self.hash.hexdigest()
            if self.header and self.count != self.size:    # the header gave the full length
                os.pwrite(fd, self.header(self.count), 0)
                with open(self.path + ".part", "rb") as f:
                    digest = hashlib.file_digest(f, "sha256").hexdigest()
            os.fsync(fd)
        finally:
            os.close(fd)
        gaps = self.take_gaps(last)
        meta = {"file": os.path.basename(self.path), "start_utc": self.began, "first_sample": self.first,
                "samples": self.count, **self.info(), "sha256": digest, "clipped_samples": self.file_clipped,
                "gap_count": len(gaps), "gaps": gaps[:MAX_GAPS_LISTED]}
        os.rename(self.path + ".part", self.path)
        write_json(self.path + ".json", meta)
        self.number += 1


def record(source, directory, stop, name="rx", file_seconds=600, seconds=None, audio=False, live_fd=None,
           offset_hz=0, gain_db=0.0, mirrored=None, min_free=2e9, buffer_seconds=30, log=lambda text: None):
    """Record until stop.why is set, the input ends, seconds are done or the disk is short: (run report, exit code)."""
    rate, fmt = source.rate, source.format
    mirrored = source.mirrored if mirrored is None else mirrored
    directory = os.path.abspath(directory)
    free = free_bytes(directory)
    if free < min_free:
        return {"result": f"not started: {free / 1e9:.2f} GB free, the minimum is {min_free / 1e9:.2f} GB"}, 5
    per_second = rate * 2 * np.dtype(FORMATS[fmt][0]).itemsize + audio * AUDIO_RATE * 2
    log(f"{free / 1e9:.1f} GB free: room for {(free - min_free) / per_second / 3600:.1f} hours")
    if clock_synchronised() is not True:
        log("WARNING: the system clock is not known to be synchronised; start times may be wrong")

    clock, started, cpu = Clock(rate), time.time(), time.process_time()
    base = os.path.join(directory, name + time.strftime("-%Y%m%dT%H%M%SZ", time.gmtime(started)))
    feed = Feed(source, stop, buffer_seconds)
    live_blocks = LIVE_BUFFER_SECONDS * AUDIO_RATE // (UpperSideband.FFT - UpperSideband.SPAN)
    live = None if live_fd is None else Drain(live_fd, live_blocks)

    def info():
        return {"rate": rate, "format": fmt, "mirrored": mirrored, "source": source.info, "clock": clock.report()}

    def audio_info():
        return {"rate": AUDIO_RATE, "format": "WAV, 16-bit mono", "sideband": "upper", "offset_hz": offset_hz,
                "gain_db": gain_db, "iq_samples_per_audio_sample": usb.m, "clock": clock.report()}

    iq = Rolling(base, "." + fmt, file_seconds * rate, fmt, info, clock.utc)
    usb = UpperSideband(rate, offset_hz, gain_db) if audio or live else None
    wav = Rolling(base, ".wav", file_seconds * AUDIO_RATE, "cs16", audio_info, lambda k: clock.utc(k * usb.m),
                  wav_header) if audio else None
    limit = math.inf if seconds is None else round(seconds * rate)
    lost_known = gap_count = 0

    def audio_out(a):
        if live and len(a):
            live.put(a.tobytes(), len(a))
        if wav:
            wav.write(a)

    def store(samples):
        if len(samples) > limit - iq.position:
            samples = samples[:limit - iq.position]
        iq.write(samples)
        if usb and len(samples):
            audio_out(usb.feed(to_complex(samples, fmt, mirrored)))
        if iq.position >= limit:
            stop.why = stop.why or "done"

    def status():
        c = clock.report()
        return (f"{iq.position / rate:.0f} s, {iq.number} files, gaps {gap_count}, clipped {iq.clipped}, "
                f"drift {c.get('drift_ppm', '-')} ppm, clock synchronised {c['synchronised']}, "
                f"waiting {feed.queue.qsize() / BLOCKS_PER_SECOND:.1f} s, free {free_bytes(directory) / 1e9:.1f} GB"
                + (f", live audio dropped {live.dropped()}" if live else ""))

    result, code = None, 0
    feed.start()
    next_disk = next_status = time.monotonic()
    while (item := feed.queue.get()) is not None:
        if code or iq.position >= limit:
            continue                           # let the source finish
        samples, lost, cause, wall, mono = item
        try:
            fill = lost if lost and lost <= MAX_FILL_SECONDS * rate else 0
            if lost != 0:
                gap_count += 1
                lost_known += lost or 0
                log(f"GAP at sample {iq.position}: {'unknown length' if lost is None else lost}, {cause}")
                iq.gaps.append((iq.position, lost, fill, cause))
                if wav:
                    a = iq.position // usb.m
                    wav.gaps.append((a, lost and -(-lost // usb.m),
                                     fill and -(-(iq.position + fill) // usb.m) - a, cause))
            clock.mark(iq.position + fill + len(samples), wall, mono)
            while fill:
                n = min(fill, rate)
                store(np.full((n, 2), 128 if fmt == "cu8" else 0, samples.dtype))
                fill -= n
            store(samples)
            if mono >= next_disk:
                next_disk = mono + 1
                if free_bytes(directory) < min_free:
                    stop.why = stop.why or "disk"
            if mono >= next_status:
                next_status = mono + STATUS_SECONDS
                log(status())
        except OSError as e:
            result, code, stop.why = f"writing failed: {e}", 5, "disk"
    for step in ((lambda: audio_out(usb.flush())) if usb and not code else None,
                 lambda: iq.finish(last=True), (lambda: wav.finish(last=True)) if wav else None):
        try:
            if step:
                step()
        except OSError as e:
            result, code = result or f"writing failed: {e}", 5

    if not code:
        for kind, number in ((rb_rx.KeyActive, 3), (rb_rx.TransmitRefused, 4), (Exception, 2)):
            if isinstance(feed.error, kind):
                result, code = f"{type(feed.error).__name__}: {feed.error}", number
                break
        else:
            if stop.why == "disk":
                result, code = f"stopped: less than {min_free / 1e9:.2f} GB free", 5
            else:
                result = stop.why or "input ended"
    undelivered = live.close(LIVE_BUFFER_SECONDS) if live else None
    report = {"result": result, "start_utc": utc(clock.start[0]) if clock.start else None, **info(),
              "samples": iq.position, "seconds": round(iq.position / rate, 3), "files": iq.number,
              "clipped_samples": iq.clipped, "gap_count": gap_count, "gap_samples_known": lost_known,
              "input_held_back_s": round(feed.held_back, 3)}
    if usb:
        report.update(audio_offset_hz=offset_hz, audio_gain_db=gain_db, audio_clipped_samples=usb.clipped)
    if live:
        report["live_audio_dropped_samples"] = undelivered
    if iq.position:
        report["cpu_s_per_signal_s"] = round((time.process_time() - cpu) / (iq.position / rate), 4)
        try:
            write_json(base + "-run.json", report)
        except OSError as e:
            log(f"run report not written: {e}")
    return report, code


def benchmark(rate, fmt, directory, audio, seconds, buffer_seconds, min_free):
    """What recording costs on this computer: (figures, exit code). Synthetic signal, no radio.

    Writes to a new directory inside directory and removes it. Figures are docs/RX_RECORD.md, Minimum hardware.
    """
    radio = fmt == "cs24_32"                          # as the Radioberry gives it
    tone = Synthetic(rate, 1800, mirrored=radio)
    size = rate // BLOCKS_PER_SECOND
    blocks = [tone.samples(i * size, (i + 1) * size) for i in range(BLOCKS_PER_SECOND)]
    if radio:
        blocks = [b.astype("<i4") << 8 for b in blocks]

    class Replay:
        """The blocks made beforehand, over and over, so that making them is not measured."""
        def __init__(self, seconds, live, stalled=None, release=None):
            self.rate, self.format, self.mirrored, self.info = rate, fmt, radio, {"type": "benchmark"}
            self.total, self.live, self.stalled, self.release = round(seconds * BLOCKS_PER_SECOND), live, stalled, release

        def run(self, emit, stop):
            start = time.monotonic()
            for n in range(self.total):
                if not self.live:                     # at the true rate
                    time.sleep(max(0, start + (n + 1) / BLOCKS_PER_SECOND - time.monotonic()))
                emit(blocks[n % len(blocks)].copy())
                if self.stalled and not n:
                    self.stalled.wait(10)
            if self.release:
                self.release.set()

    def peak_mb():
        return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1)      # Linux: KiB

    def run(source, where):
        return record(source, where, Stop(), audio=audio, min_free=min_free, buffer_seconds=buffer_seconds)

    figures = {"benchmark": "rx_record", "machine": os.uname().machine, "cpus": os.cpu_count(), "rate": rate,
               "format": fmt, "audio": audio, "signal_s": seconds, "buffer_s": buffer_seconds}
    with tempfile.TemporaryDirectory(prefix="bench-", dir=directory) as d:
        report, code = run(Replay(seconds, False), d)
        if code:
            return {**figures, "result": report["result"]}, code
        written = sum(e.stat().st_size for e in os.scandir(d) if e.name.endswith(("." + fmt, ".wav")))
        figures.update(cpu_s_per_signal_s=report["cpu_s_per_signal_s"], peak_rss_mb=peak_mb(),
                       write_bytes_per_s=round(written / report["seconds"]),
                       input_held_back_s=report["input_held_back_s"])
    # The longest stall: hold the writing, give a live source more than the buffer takes, see what was kept.
    stalled, release, put = threading.Event(), threading.Event(), Rolling.put

    def stuck(self, data):
        stalled.set()
        release.wait(60)
        put(self, data)

    with tempfile.TemporaryDirectory(prefix="bench-", dir=directory) as d:
        Rolling.put = stuck
        try:
            report, code = run(Replay(buffer_seconds + 5, True, stalled, release), d)
        finally:
            Rolling.put = put
        if code:
            return {**figures, "result": report["result"]}, code
    figures.update(longest_stall_s=round((report["samples"] - report["gap_samples_known"]) / rate, 2),
                   peak_rss_buffer_full_mb=peak_mb())

    if radio and rate in rb_rx.RATES:                 # what rb_rx.py adds: decoding a packet of 126 samples
        rx = rb_rx.Receiver(1, 1, rate, 0)            # nothing is sent: only accept() is called
        packet = b"\xef\xfe\x01\x06" + bytes(4) + 2 * (rb_rx.SYNC + bytes(509))
        began = time.process_time()
        for n in range(4000):
            rx.accept(packet[:4] + struct.pack(">I", n) + packet[8:])
        figures["radioberry_decode_cpu_s_per_signal_s"] = round((time.process_time() - began) / 4000 * rate / 126, 4)
        rx.sock.close()
    return figures, 0


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--source", choices=["stdin", "radioberry", "synthetic"], required=True)
    a.add_argument("--rate", type=int, default=48000, help="I/Q samples per second (default 48000)")
    a.add_argument("--format", choices=sorted(FORMATS), help="stdin: sample format, interleaved I Q, little-endian")
    a.add_argument("--freq", type=int, help="radioberry: receive frequency, Hz")
    a.add_argument("--gain", type=int, default=20, help="radioberry: front-end gain, -12 to 48 dB (default 20)")
    a.add_argument("--port", type=int, default=1024, help="radioberry: port of the host program on this machine")
    a.add_argument("--tone-hz", type=int, default=1800, help="synthetic: tone above the centre (default 1800)")
    a.add_argument("--mirrored", choices=["auto", "yes", "no"], default="auto",
                   help="the source's spectrum is mirrored (auto: yes for radioberry only)")
    a.add_argument("--out-dir", required=True, help="existing directory for the files")
    a.add_argument("--name", default="rx", help="start of the file names (default rx)")
    a.add_argument("--file-seconds", type=int, default=600, help="length of each file, 1 to 3600 (default 600)")
    a.add_argument("--seconds", type=float, help="stop after this much signal (default: never)")
    a.add_argument("--audio", action="store_true", help="also write 48 kHz upper-sideband WAV files")
    a.add_argument("--audio-stdout", action="store_true", help="also send that audio to stdout, raw S16_LE mono")
    a.add_argument("--audio-offset-hz", type=int, default=0, help="audio's 0 Hz, relative to the I/Q centre (default 0)")
    a.add_argument("--audio-gain-db", type=float, default=0.0, help="0: full-scale I/Q gives full-scale audio")
    a.add_argument("--min-free-gb", type=float, default=2.0, help="stop when less is free (default 2)")
    a.add_argument("--buffer-seconds", type=float, default=30, help="signal held in memory while the disk is slow")
    a.add_argument("--benchmark", action="store_true",
                   help="synthetic: measure this computer for --seconds (default 60), print one JSON line; "
                        "--format cs24_32 to measure as for a Radioberry")
    args = a.parse_args()
    if args.rate <= 0:
        a.error("--rate must be positive")
    if not 1 <= args.file_seconds <= 3600:
        a.error("--file-seconds must be 1 to 3600")
    if args.seconds is not None and args.seconds <= 0:
        a.error("--seconds must be positive")
    if args.min_free_gb < 0.1:
        a.error("--min-free-gb must be at least 0.1")
    if not 1 <= args.buffer_seconds <= 600:
        a.error("--buffer-seconds must be 1 to 600")
    if not args.name or os.path.basename(args.name) != args.name:
        a.error("--name must not contain a directory")
    if not os.path.isdir(args.out_dir):
        a.error("--out-dir is not a directory")
    if args.audio or args.audio_stdout:
        if args.rate % AUDIO_RATE:
            a.error(f"audio needs a --rate that is a multiple of {AUDIO_RATE}")
        if args.audio_offset_hz < -args.rate / 2 or args.audio_offset_hz + 3600 > args.rate / 2:
            a.error("the audio band is outside the I/Q band")
    if args.audio_stdout and sys.stdout.isatty():
        a.error("--audio-stdout needs a pipe or a file, not a terminal")
    if args.benchmark:
        if args.source != "synthetic" or args.audio_stdout or args.format not in (None, "cs16", "cs24_32"):
            a.error("--benchmark needs --source synthetic, no --audio-stdout, and --format cs16 or cs24_32")
        figures, code = benchmark(args.rate, args.format or "cs16", args.out_dir, args.audio, args.seconds or 60,
                                  args.buffer_seconds, args.min_free_gb * 1e9)
        print(json.dumps(figures))
        return code
    if args.source == "stdin":
        if not args.format:
            a.error("--source stdin needs --format")
        source = Stdin(args.rate, args.format)
    elif args.source == "radioberry":
        if args.freq is None or not 0 < args.freq <= 38_000_000:
            a.error("--source radioberry needs --freq, 1 to 38000000")
        if args.rate not in rb_rx.RATES or not -12 <= args.gain <= 48:
            a.error(f"radioberry: --rate must be one of {sorted(rb_rx.RATES)} and --gain -12 to 48")
        source = Radioberry(args.rate, args.freq, args.gain, args.port)
    else:
        source = Synthetic(args.rate, args.tone_hz)

    stop = Stop()

    def on_signal(number, _):
        stop.why = stop.why or f"stopped by {signal.Signals(number).name}"
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        if signal.getsignal(s) != signal.SIG_IGN:          # nohup
            signal.signal(s, on_signal)

    messages = Drain(2, 100)                   # a stuck terminal must not stop the recording either

    def log(text):
        messages.put(f"rx_record: {text}\n".encode())
    report, code = record(
        source, args.out_dir, stop, args.name, args.file_seconds, args.seconds, args.audio,
        1 if args.audio_stdout else None, args.audio_offset_hz, args.audio_gain_db,
        None if args.mirrored == "auto" else args.mirrored == "yes", args.min_free_gb * 1e9, args.buffer_seconds, log)
    log(json.dumps(report))
    messages.close(2)
    sys.stdout = None                          # nothing buffered there; a closed pipe must not change the exit code
    return code


if __name__ == "__main__":
    sys.exit(main())
