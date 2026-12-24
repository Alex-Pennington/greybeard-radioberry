#!/usr/bin/env python3
"""Receive-only openHPSDR protocol 1 client for the Radioberry Juice host program.

Records one receiver from 127.0.0.1 to a raw file (interleaved I, Q; little-endian int32
holding the radio's 24-bit samples) with a JSON sidecar. The Radioberry's spectrum is mirrored:
use I - jQ.

It cannot transmit: the MOX bit and all transmit samples are constant zero, and
check_outgoing() inspects every packet just before it is sent.

Exit codes: 0 done, 1 interrupted, 2 no radio, no samples, constant ones or a cut FPGA, 3 key/PTT input active, 4 packet refused.

Protocol: Metis "How it works" V1.33, openHPSDR USB protocol V1.60, Hermes-Lite 2 wiki "Protocol".
"""
import argparse
import datetime
import json
import signal
import socket
import struct
import sys
import time

import numpy as np

HOST = "127.0.0.1"
RATES = {48000: 0, 96000: 1, 192000: 2, 384000: 3}
SIZE = 1032                   # the host program forwards 1032 bytes whatever it was sent
SYNC = b"\x7f\x7f\x7f"
EP2_PERIOD = 126 / 48000      # data to the radio is always paced at 48 kHz
FULL_SCALE = 2**23
NO_DATA_SECONDS = 3.0

# C0 values this client may send (register address << 1, MOX = 0).
CONFIG, RX1_FREQ, DRIVE_PA, LNA_GAIN = 0x00, 0x04, 0x12, 0x14
ALLOWED = {CONFIG, RX1_FREQ, DRIVE_PA, LNA_GAIN}

DISCOVER = b"\xef\xfe\x02".ljust(SIZE, b"\0")
START = b"\xef\xfe\x04\x01".ljust(SIZE, b"\0")
STOP = b"\xef\xfe\x04\x00".ljust(SIZE, b"\0")


class TransmitRefused(Exception):
    pass


class RadioError(Exception):
    pass


class KeyActive(Exception):
    pass


class FpgaCut(RadioError):
    def __init__(self):
        super().__init__("every sample is -1: the FPGA was cut or is not loaded. Its key flag means nothing then")


_held = {}


def hold_radio(port):
    """One program at a time may use the radio: every Receiver takes this lock, and holds it until its program
    and the cutoff process end. It is a name in the kernel, so no file can be deleted to get round it."""
    if port not in _held:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        try:
            s.bind(f"\0rb_play.{port}")
        except OSError:
            s.close()
            raise RadioError("the radio is in use: another rb_play is running, or another program that uses it, or a cutoff is still "
                             "trying to cut. If a cut has failed, THE RADIO MAY STILL BE KEYED: SWITCH OFF ITS POWER") from None
        _held[port] = s


def data_packet(seq, registers):
    """Two frames, each one (C0, 4 data bytes) and 504 zero bytes of speaker and transmit samples."""
    frames = b"".join(SYNC + bytes([c0]) + data + bytes(504) for c0, data in registers)
    return b"\xef\xfe\x01\x02" + struct.pack(">I", seq) + frames


def check_outgoing(p):
    """Raise unless this packet is one that cannot key the radio."""
    if len(p) != SIZE:
        raise TransmitRefused(f"length {len(p)}")
    if (p[11] | p[523]) & 1:
        raise TransmitRefused("MOX bit set")
    if p in (DISCOVER, START, STOP):
        return
    if p[:4] != b"\xef\xfe\x01\x02":
        raise TransmitRefused("unknown packet type")
    for f in (8, 520):
        if p[f:f + 3] != SYNC or p[f + 3] not in ALLOWED:
            raise TransmitRefused(f"register 0x{p[f + 3]:02x} not allowed")
        if p[f + 3] == DRIVE_PA and any(p[f + 4:f + 8]):
            raise TransmitRefused("drive or PA not zero")
        if any(p[f + 8:f + 512]):
            raise TransmitRefused("transmit samples not zero")


def all_ones(p):
    """True if a data packet ends in samples that are all -1. A cut or unloaded FPGA reads as all ones; seen on the
    real radio. Its key flag then reads as active, which is false. The packet's first samples can be from before the cut."""
    return b"".join(p[i:i + 6] for i in range(904, SIZE, 8)) == b"\xff" * 96


class Receiver:
    def __init__(self, port, freq, rate, gain):
        hold_radio(port)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.sock.settimeout(EP2_PERIOD / 2)
        self.addr = (HOST, port)
        self.rate = rate
        self.registers = [
            (CONFIG, bytes([RATES[rate], 0, 0, 0x04])),        # one receiver, duplex
            (RX1_FREQ, struct.pack(">I", freq)),
            (DRIVE_PA, bytes(4)),                              # drive 0, PA off
            (LNA_GAIN, bytes([0, 0, 0, 0x40 | (gain + 12)])),  # -12 to +48 dB
        ]
        self.tx_seq = 0
        self.expected = None
        self.packets = self.samples = self.gaps = self.missing = 0
        self.clipped = self.overloads = 0
        self.gap_at = []
        self.sum_sq = 0.0
        self.first_sample, self.varied = None, False    # a cut or unloaded FPGA sends samples that never change
        self.last_sample, self.changed_at = None, 0     # the sample number up to which they changed
        self.first_at = self.last_at = None

    def send(self, packet):
        check_outgoing(packet)
        self.sock.sendto(packet, self.addr)

    def send_registers(self):
        k = self.tx_seq * 2 % len(self.registers)
        self.send(data_packet(self.tx_seq, self.registers[k:k + 2]))
        self.tx_seq += 1

    def discover(self):
        for _ in range(5):
            self.send(DISCOVER)
            end = time.monotonic() + 0.5
            while time.monotonic() < end:
                try:
                    r = self.sock.recv(2048)
                except socket.timeout:
                    continue
                except ConnectionRefusedError:
                    time.sleep(0.1)
                    continue
                if len(r) >= 11 and r[:2] == b"\xef\xfe" and r[2] in (2, 3):
                    return {"gateware": r[9], "board_id": r[10]}
        raise RadioError(f"no radio answered on {HOST}:{self.addr[1]}")

    def stop(self):
        for _ in range(3):
            self.send(STOP)
            time.sleep(0.01)

    def accept(self, p):
        """Decode one packet from the radio; None if it is not receiver data."""
        if len(p) != SIZE or p[:4] != b"\xef\xfe\x01\x06" or p[8:11] != SYNC or p[520:523] != SYNC:
            return None
        seq = struct.unpack(">I", p[4:8])[0]
        lost = 0 if self.expected is None else (seq - self.expected) % 2**32
        if lost:
            self.gaps += 1
            self.gap_at.append({"sample": self.samples, "expected": self.expected, "got": seq})
            if lost < 2**31:
                self.missing += lost
        self.expected = (seq + 1) % 2**32
        for c0, c1 in ((p[11], p[12]), (p[523], p[524])):
            if c0 & 0x80:
                continue
            if c0 & 0x05:
                if all_ones(p):
                    raise FpgaCut
                raise KeyActive(f"radio reports its key or PTT input active (C0=0x{c0:02x})")
            if c0 & 0x78 == 0 and c1 & 1:
                self.overloads += 1
        raw = np.frombuffer(p[16:520] + p[528:1032], np.uint8).reshape(-1, 8)[:, :6].astype(np.int32)
        iq = np.empty((126, 2), "<i4")
        for col in (0, 1):
            b = raw[:, col * 3:col * 3 + 3]
            v = b[:, 0] << 16 | b[:, 1] << 8 | b[:, 2]
            iq[:, col] = v - ((v & 0x800000) << 1)
        self.clipped += int(((iq >= FULL_SCALE - 1) | (iq <= -FULL_SCALE)).any(axis=1).sum())
        self.sum_sq += float((iq.astype(float) ** 2).sum())
        if self.first_sample is None:
            self.first_sample = iq[0].copy()
        self.varied = self.varied or bool((iq != self.first_sample).any())
        if self.last_sample is None or (iq != self.last_sample).any():
            self.changed_at = self.samples + 126
        self.last_sample = iq[-1].copy()
        self.last_at = time.monotonic()
        if self.first_at is None:
            self.first_at = self.last_at
        self.packets += 1
        self.samples += 126
        return iq

    def measured_rate(self):
        """Samples per second by this computer's clock; shows loss that sequence numbers cannot."""
        if self.packets < 2 or self.last_at == self.first_at:
            return None
        return round((self.samples - 126) / (self.last_at - self.first_at), 2)

    def constant_seconds(self):
        """How long the samples had not changed at the end. Noise always changes, so that means a cut or unloaded FPGA."""
        return round((self.samples - self.changed_at) / self.rate, 1)

    def look_again(self):
        """The key flag was active while the samples still changed. After a cut the two need not come in the same packet, so
        see whether the samples turn into -1 within 0.1 s."""
        end = time.monotonic() + 0.1
        while time.monotonic() < end:
            try:
                p = self.sock.recv(2048)
            except OSError:
                continue
            if p[:4] == b"\xef\xfe\x01\x06" and all_ones(p):
                raise FpgaCut

    def record(self, out, seconds):
        for _ in range(4):
            self.send_registers()
            time.sleep(0.005)
        self.send(START)
        now = time.monotonic()
        next_send, last_data = now, now
        while self.samples < seconds * self.rate:
            now = time.monotonic()
            if now - next_send > 0.5:      # after a stall, resume the pace; do not burst
                next_send = now
            while now >= next_send:
                self.send_registers()
                next_send += EP2_PERIOD
            try:
                iq = self.accept(self.sock.recv(2048))
            except socket.timeout:
                iq = None
            except KeyActive:
                self.look_again()
                raise
            if iq is not None:
                out.write(iq.tobytes())
                last_data = now
            elif now - last_data > NO_DATA_SECONDS:
                raise RadioError(f"no samples for {NO_DATA_SECONDS:.0f} s")


def main():
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("--freq", type=int, required=True, help="receive frequency, Hz")
    a.add_argument("--rate", type=int, choices=sorted(RATES), default=48000, help="samples per second")
    a.add_argument("--seconds", type=float, default=60)
    a.add_argument("--gain", type=int, default=20, help="front-end gain, -12 to 48 dB (default 20)")
    a.add_argument("--out", required=True, help="raw I/Q file; the sidecar is OUT.json")
    a.add_argument("--port", type=int, default=1024)
    args = a.parse_args()
    if not 0 < args.freq <= 38_000_000:
        a.error("--freq must be 1 to 38000000")
    if not -12 <= args.gain <= 48:
        a.error("--gain must be -12 to 48")

    def interrupted(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)

    try:
        rx = Receiver(args.port, args.freq, args.rate, args.gain)
    except RadioError as e:
        print(f"rb_rx: {e}", file=sys.stderr)
        return 2
    radio, result, code, cut = None, "ok", 0, False
    start = datetime.datetime.now(datetime.timezone.utc)
    try:
        radio = rx.discover()
        with open(args.out, "wb") as out:
            start = datetime.datetime.now(datetime.timezone.utc)
            try:
                rx.record(out, args.seconds)
            finally:
                rx.stop()
    except KeyboardInterrupt:
        result, code = "interrupted", 1
    except (RadioError, OSError) as e:
        result, code, cut = str(e), 2, isinstance(e, FpgaCut)
    except KeyActive as e:
        result, code = str(e), 3
    except TransmitRefused as e:
        result, code = f"packet refused: {e}", 4
    still = rx.constant_seconds()
    if still and not code:
        result, code = f"the samples were constant for the last {still} s: is the FPGA loaded?", 2
    if radio is not None:
        mean_sq = rx.sum_sq / rx.samples if rx.samples else 0
        meta = {
            "utc_start": start.isoformat(), "freq_hz": args.freq, "rate": args.rate, "gain_db": args.gain,
            "format": "int32 little-endian, interleaved I Q, 24-bit samples", "radio": radio,
            "samples": rx.samples, "packets": rx.packets, "sequence_gaps": rx.gaps,
            "missing_packets": rx.missing, "measured_rate": rx.measured_rate(), "gap_at": rx.gap_at[:1000], "clipped_samples": rx.clipped,
            "adc_overload_packets": rx.overloads,
            "power_dbfs": round(10 * np.log10(mean_sq / FULL_SCALE**2), 2) if mean_sq else None,
            "samples_at_end": "all -1" if cut else f"constant for the last {still} s" if still else "changing" if rx.samples else "none",
            "result": result,
        }
        with open(args.out + ".json", "w") as f:
            json.dump(meta, f, indent=1)
        print(json.dumps({k: v for k, v in meta.items() if k != "gap_at"}))
    if code:
        print(f"rb_rx: {result}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main())
