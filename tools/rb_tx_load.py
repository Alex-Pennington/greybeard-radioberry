#!/usr/bin/env python3
"""Short transmit test tones into a dummy load, recording what the receiver hears meanwhile.

For the bare Radioberry only: a 50 ohm load on RF-OUT, no antenna and no amplifier connected.
Keys for at most 5 s, then unkeys and stops. The PA and tuner bits cannot be set.

The host program repeats the key command until told otherwise, even if this tool has died. So a
separate process resets the FPGA if this tool dies, stalls for 0.5 s, or stays keyed too long.
"""
import argparse
import json
import os
import select
import shlex
import signal
import subprocess
import sys
import time

import numpy as np

import rb_rx
from rb_rx import EP2_PERIOD, SIZE, SYNC, RadioError, TransmitRefused

TX_FREQ = 0x02
KEYED_ALLOWED = rb_rx.ALLOWED | {TX_FREQ}
MAX_KEY = 5.0
QUIET = 0.5                               # receive only, before and after
CUT = "sudo -n pinctrl set 27 op dl"      # FPGA nCONFIG low: the FPGA loses its program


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


def cutoff(fd, command, limit):
    """Child process. Heartbeats arrive on fd; 'd' means safely unkeyed. Anything else cuts."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if not select.select([fd], [], [], 0.5)[0]:
            break
        data = os.read(fd, 4096)
        if b"d" in data:
            os._exit(0)
        if not data:
            break
    subprocess.run(shlex.split(command))
    os._exit(9)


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

    def send_keyed(self):
        k = self.tx_seq * 2 % len(self.live)
        regs = [self.live[k], self.live[(k + 1) % len(self.live)]]
        p = keyed_packet(self.tx_seq, regs, tone_samples(self.tx_samples, self.a.tone, self.a.amp))
        check_keyed(p)
        self.sock.sendto(p, self.addr)
        self.tx_seq += 1
        self.tx_samples += 126

    def phase(self, out, seconds, send, beat=None):
        """Send at the 48 kHz pace for this long, writing whatever is received."""
        start = next_send = last_data = time.monotonic()
        while (now := time.monotonic()) - start < seconds:
            while now >= next_send:
                send()
                next_send += EP2_PERIOD
            if beat is not None:
                os.write(beat, b"k")
            try:
                p = self.sock.recv(2048)
            except TimeoutError:
                p = b""
            if len(p) == SIZE and (p[11] | p[523]) & 1:
                self.key_active_seen += 1
                p = p[:11] + bytes([p[11] & 0xFA]) + p[12:523] + bytes([p[523] & 0xFA]) + p[524:]
            iq = self.accept(p)
            if iq is not None:
                out.write(iq.tobytes())
                last_data = now
            elif now - last_data > 1.0:
                raise RadioError("no samples for 1 s")

    def unkey(self, w):
        # The host program repeats its key state every 0.1 s; outlast several of those.
        for _ in range(int(QUIET / EP2_PERIOD)):
            self.send_registers()
            os.write(w, b"k")
            time.sleep(EP2_PERIOD)

    def run(self, out):
        for _ in range(4):
            self.send_registers()
            time.sleep(0.005)
        self.send(rb_rx.START)
        marks = []
        try:
            self.phase(out, QUIET, self.send_registers)
            r, w = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(w)
                cutoff(r, self.a.cut_command, self.a.key + 2 * QUIET + 1)
            os.close(r)
            marks.append(self.samples)
            try:
                self.phase(out, self.a.key, self.send_keyed, w)
            finally:
                marks.append(self.samples)
                self.unkey(w)
                os.write(w, b"d")
                os.close(w)
                self.cut_status = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
            self.phase(out, QUIET, self.send_registers)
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

    t = LoadTest(a)
    try:
        radio = t.discover()
        with open(a.out, "wb") as out:
            marks = t.run(out)
    except KeyboardInterrupt:
        print("rb_tx_load: interrupted, unkeyed", file=sys.stderr)
        return 1
    except (RadioError, TransmitRefused, OSError) as e:
        print(f"rb_tx_load: {e}", file=sys.stderr)
        return 2
    if t.cut_status:
        print("rb_tx_load: the cutoff fired", file=sys.stderr)
        return 5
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
