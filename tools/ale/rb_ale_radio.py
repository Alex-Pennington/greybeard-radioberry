#!/usr/bin/env python3
"""Makes the Radioberry look like ale-scan's "cat-audio" receiver. Receive only.

ale-scan (MARSCOM APP, --source cat-audio) starts two programs and this is behind both:

  its CAT helper   rb_ale_radio.py serve --data-file CONF --port SOCKET
                   Owns the radio through rb_rx.Receiver, so every packet passes its transmit check.
                   "set HZ" on stdin tunes, answered "ok HZ"; "quit" or end of input stops the radio.
  its "arecord"    the arecord script in this directory, found first on PATH. Given -D SOCKET, it copies the
                   upper-sideband audio (S16_LE, 48 kHz, mono) that serve writes to that socket.

CONF is JSON: gain_db, port, cat_p95_ms, after_set_ms, audio_gain_db (all optional).
"""
import argparse
import json
import os
import select
import socket
import struct
import sys
import time

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import rb_rx  # noqa: E402

RATE = 48000
BLOCK = 504                    # 4 radio packets, 10.5 ms
TAPS = 511
PASS = (250.0, 3350.0)         # audio kept, Hz; ale-scan itself uses 300-3300
STATUS_SECONDS = 60


class UpperSideband:
    """24-bit I/Q in, S16 audio of the upper sideband out."""

    def __init__(self, gain_db):
        n = np.arange(TAPS) - (TAPS - 1) / 2
        half = (PASS[1] - PASS[0]) / 2
        h = np.sinc(2 * half / RATE * n) * np.hamming(TAPS)
        h = h / h.sum() * np.exp(2j * np.pi * (PASS[0] + PASS[1]) / 2 / RATE * n)
        self.h, self.tail = h, np.zeros(TAPS - 1, complex)
        self.scale = 10 ** (gain_db / 20) * 32768 / rb_rx.FULL_SCALE
        self.clipped = 0
        self.sum_sq, self.count = 0.0, 0

    def __call__(self, iq):
        z = np.concatenate([self.tail, iq[:, 0] - 1j * iq[:, 1]])      # the radio's spectrum is mirrored
        self.tail = z[-(TAPS - 1):]
        a = np.convolve(z, self.h, "valid").real * self.scale
        self.clipped += int((np.abs(a) > 32767).sum())
        self.sum_sq += float((a * a).sum())
        self.count += len(a)
        return np.clip(np.round(a), -32768, 32767).astype("<i2").tobytes()

    def level_db(self):
        r = 10 * np.log10(self.sum_sq / self.count / 32768**2) if self.count and self.sum_sq else -999.0
        self.sum_sq, self.count = 0.0, 0
        return r


def say(line):
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def log(text):
    print(f"rb_ale_radio: {text}", file=sys.stderr, flush=True)


def start_radio(port, freq, gain):
    """The first session after the driver loads ignores the gain, so run and stop a short one first."""
    rx = rb_rx.Receiver(port, freq, RATE, gain)
    radio = rx.discover()

    class Null:
        def write(self, _):
            pass
    try:
        rx.record(Null(), 0.3)
    finally:
        rx.stop()
    rx.sock.close()
    rx = rb_rx.Receiver(port, freq, RATE, gain)
    rx.discover()
    for _ in range(4):
        rx.send_registers()
        time.sleep(0.005)
    rx.send(rb_rx.START)
    return rx, radio


def serve(conf, path):
    port, gain = conf.get("port", 1024), conf.get("gain_db", 20)
    if not -12 <= gain <= 48:
        raise rb_rx.RadioError("gain_db must be -12 to 48")
    if os.path.exists(path):
        os.unlink(path)
    listen = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listen.bind(path)
    os.chmod(path, 0o600)
    listen.listen(1)
    rx, radio = start_radio(port, 10_000_000, gain)
    rx.sock.setblocking(False)
    audio, client, blocks, commands = UpperSideband(conf.get("audio_gain_db", 45)), None, [], b""
    dropped = 0
    try:
        say(f"ready set-only cat_p95_ms={conf.get('cat_p95_ms', 5)} after_set_ms={conf.get('after_set_ms', 0)}")
        log(f"radio {radio}, gain {gain} dB, receive only")
        now = time.monotonic()
        next_send, last_data, next_status = now, now, now + STATUS_SECONDS
        while True:
            now = time.monotonic()
            if now - next_send > 0.5:
                next_send = now
            while now >= next_send:
                rx.send_registers()
                next_send += rb_rx.EP2_PERIOD
            ready, _, _ = select.select([rx.sock, sys.stdin.fileno(), listen], [], [],
                                        max(0, next_send - time.monotonic()))
            if sys.stdin.fileno() in ready:
                got = os.read(sys.stdin.fileno(), 4096)
                if not got:
                    return
                commands += got
                while b"\n" in commands:
                    line, commands = commands.split(b"\n", 1)
                    word = line.decode("ascii", "replace").split()
                    if word == ["quit"]:
                        return
                    if len(word) == 2 and word[0] == "set" and word[1].isdigit() and 0 < int(word[1]) <= 38_000_000:
                        rx.registers[1] = (rb_rx.RX1_FREQ, struct.pack(">I", int(word[1])))
                        rx.send(rb_rx.data_packet(rx.tx_seq, [rx.registers[1]] * 2))
                        rx.tx_seq += 1
                        say(f"ok {word[1]}")
                    else:
                        say("fail not a receive frequency")
            if listen in ready:
                if client:
                    client.close()
                client, _ = listen.accept()
                client.setblocking(False)
            if rx.sock in ready:
                while True:
                    try:
                        iq = rx.accept(rx.sock.recv(2048))
                    except BlockingIOError:
                        break
                    if iq is None:
                        continue
                    last_data = now
                    blocks.append(iq)
                    if len(blocks) * 126 >= BLOCK:
                        out = audio(np.concatenate(blocks))
                        blocks = []
                        if client:
                            try:
                                if client.send(out) != len(out):
                                    raise BlockingIOError
                            except BlockingIOError:      # a partial write would misalign samples: start again
                                dropped += 1
                                client.close()
                                client = None
                                log("the audio reader fell behind: closed")
                            except OSError:
                                client.close()
                                client = None
            if now - last_data > rb_rx.NO_DATA_SECONDS:
                raise rb_rx.RadioError("the radio stopped sending samples")
            if now >= next_status:
                next_status += STATUS_SECONDS
                log(f"rate {rx.measured_rate()} gaps {rx.gaps} radio-clipped {rx.clipped} audio {audio.level_db():.1f} dBFS "
                    f"audio-clipped {audio.clipped} dropped {dropped}")
    finally:
        rx.sock.setblocking(True)
        rx.stop()
        if client:
            client.close()
        listen.close()
        if os.path.exists(path):
            os.unlink(path)


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("command", choices=["serve"])
    a.add_argument("--data-file", required=True)
    a.add_argument("--port", required=True, help="the audio socket to make")
    args = a.parse_args()
    try:
        with open(args.data_file) as f:
            conf = json.load(f)
        serve(conf, args.port)
    except (rb_rx.RadioError, rb_rx.KeyActive, rb_rx.TransmitRefused, OSError, ValueError) as e:
        say(f"fail {e}")
        log(str(e))
        return 2
    except KeyboardInterrupt:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
