"""Tests for rb_rx.py against a fake radio on loopback. Run: python3 -m unittest discover -s tools"""
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_rx  # noqa: E402

CLIENT = os.path.join(HERE, "rb_rx.py")


class FakeRadio(threading.Thread):
    """Answers discovery, streams a tone after start, keeps every packet it is sent."""

    def __init__(self, tone_hz=1000.0, rate=48000, amplitude=0.25, drop=(), key=0, overload=False,
                 silent=False):
        super().__init__(daemon=True)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.001)
        self.port = self.sock.getsockname()[1]
        self.forget_cut()               # a new simulated radio was never cut
        self.tone, self.rate, self.amp = tone_hz, rate, amplitude
        self.drop, self.key, self.overload, self.silent = set(drop), key, overload, silent
        self.received = []
        self.quit = False

    def forget_cut(self):
        if os.path.exists(f"/dev/shm/rb_cut.{self.port}"):          # rb_tx_load.cut_mark()
            os.unlink(f"/dev/shm/rb_cut.{self.port}")

    def packet(self, seq):
        n = np.arange(seq * 126, (seq + 1) * 126)
        z = self.amp * np.exp(2j * np.pi * self.tone * n / self.rate)
        i = np.clip(np.round(z.real * 2**23), -2**23, 2**23 - 1).astype(int)
        q = np.clip(np.round(z.imag * 2**23), -2**23, 2**23 - 1).astype(int)
        body = np.zeros((126, 8), np.uint8)
        for col, v in ((0, i), (3, q)):
            for b in range(3):
                body[:, col + b] = (v >> (16 - 8 * b)) & 0xFF
        head = b"\x7f\x7f\x7f" + bytes([self.key, int(self.overload), 0, 0, 0])
        return (b"\xef\xfe\x01\x06" + struct.pack(">I", seq) + head + body[:63].tobytes()
                + head + body[63:].tobytes())

    def run(self):
        peer, started, seq = None, None, 0
        while not self.quit:
            try:
                data, addr = self.sock.recvfrom(2048)
                self.received.append(data)
                if data[:3] == b"\xef\xfe\x02":
                    self.sock.sendto((b"\xef\xfe\x02" + bytes(6) + b"\x49\x06").ljust(60, b"\0"), addr)
                elif data[:4] == b"\xef\xfe\x04\x01":
                    peer, started, seq = addr, time.monotonic(), 0
                elif data[:4] == b"\xef\xfe\x04\x00":
                    started = None
            except socket.timeout:
                pass
            if started is not None and not self.silent:
                # At most 20 at a time, so a slow computer still reads the stop packet.
                for _ in range(20):
                    if seq * 126 >= (time.monotonic() - started) * self.rate:
                        break
                    if seq not in self.drop:
                        self.sock.sendto(self.packet(seq), peer)
                    seq += 1
        self.forget_cut()
        self.sock.close()


class ClientRun(unittest.TestCase):
    def radio(self, **kw):
        r = FakeRadio(**kw)
        r.start()
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        return r

    def run_client(self, radio, *extra, expect=0):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        out = os.path.join(d.name, "x.iq")
        p = subprocess.run([sys.executable, CLIENT, "--port", str(radio.port), "--freq", "10000000",
                            "--seconds", "1", "--out", out, *extra], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, expect, p.stderr)
        time.sleep(0.05)
        meta = None
        if os.path.exists(out + ".json"):
            with open(out + ".json") as f:
                meta = json.load(f)
        iq = np.fromfile(out, "<i4").reshape(-1, 2) if os.path.exists(out) else None
        return meta, iq, p

    def assert_never_keyed(self, radio):
        self.assertGreater(len(radio.received), 0)
        for p in radio.received:
            self.assertEqual(len(p), 1032)
            self.assertEqual(p[11] & 1, 0)
            self.assertEqual(p[523] & 1, 0)
            self.assertFalse(any(p[16:520]) or any(p[528:1032]))

    def assert_stopped(self, radio):
        self.assertEqual(radio.received[-1][:4], b"\xef\xfe\x04\x00")

    def test_tone_frequency_and_clean_run(self):
        r = self.radio(tone_hz=1000.0)
        meta, iq, _ = self.run_client(r)
        z = iq[:, 0] + 1j * iq[:, 1]
        peak = np.fft.fftfreq(len(z), 1 / 48000)[np.argmax(np.abs(np.fft.fft(z * np.hanning(len(z)))))]
        self.assertAlmostEqual(peak, 1000.0, delta=1.5)
        self.assertEqual(meta["missing_packets"], 0)
        self.assertEqual(meta["sequence_gaps"], 0)
        self.assertEqual(meta["clipped_samples"], 0)
        self.assertEqual(meta["samples"], len(iq))
        self.assertGreaterEqual(len(iq), 48000)
        self.assert_never_keyed(r)
        self.assert_stopped(r)

    def test_rate_is_measured_against_the_clock(self):
        # A radio that loses samples but numbers its packets in order: only the clock shows it.
        meta, _, _ = self.run_client(self.radio(rate=43200), "--seconds", "2")
        self.assertEqual(meta["sequence_gaps"], 0)
        self.assertAlmostEqual(meta["measured_rate"], 43200, delta=43200 * 0.01)

    def test_negative_tone_keeps_its_sign(self):
        _, iq, _ = self.run_client(self.radio(tone_hz=-3000.0))
        z = iq[:, 0] + 1j * iq[:, 1]
        peak = np.fft.fftfreq(len(z), 1 / 48000)[np.argmax(np.abs(np.fft.fft(z)))]
        self.assertAlmostEqual(peak, -3000.0, delta=1.5)

    def test_dropped_packets_are_counted(self):
        meta, _, _ = self.run_client(self.radio(drop=(50, 51, 90)))
        self.assertEqual(meta["sequence_gaps"], 2)
        self.assertEqual(meta["missing_packets"], 3)

    def test_clipping_and_overload_are_counted(self):
        meta, _, _ = self.run_client(self.radio(amplitude=1.5, overload=True))
        self.assertGreater(meta["clipped_samples"], 0)
        self.assertGreater(meta["adc_overload_packets"], 0)

    def test_settings_sent(self):
        r = self.radio(rate=192000)
        self.run_client(r, "--rate", "192000", "--gain", "20")
        frames = {f[0]: f[1:5] for p in r.received if p[:4] == b"\xef\xfe\x01\x02"
                  for f in (p[11:16], p[523:528])}
        self.assertEqual(frames[0x00][0] & 3, 2)
        self.assertEqual(frames[0x04], struct.pack(">I", 10000000))
        self.assertEqual(frames[0x12], bytes(4))              # drive 0, PA off
        self.assertEqual(frames[0x14], bytes([0, 0, 0, 0x40 | 32]))
        self.assertEqual(set(frames), {0x00, 0x04, 0x12, 0x14})

    def test_key_input_active_aborts_and_stops(self):
        for key in (1, 4):
            r = self.radio(key=key)
            _, _, p = self.run_client(r, expect=3)
            self.assertIn("key", p.stderr.lower())
            self.assert_stopped(r)

    def test_no_samples_is_an_error_and_stops(self):
        r = self.radio(silent=True)
        self.run_client(r, expect=2)
        self.assert_stopped(r)

    def test_signals_stop_the_radio(self):
        for sig in (signal.SIGINT, signal.SIGTERM):
            r = self.radio()
            with tempfile.TemporaryDirectory() as d:
                p = subprocess.Popen([sys.executable, CLIENT, "--port", str(r.port), "--freq", "5000000",
                                      "--seconds", "60", "--out", os.path.join(d, "x.iq")],
                                     stderr=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
                time.sleep(1)
                p.send_signal(sig)
                self.assertNotEqual(p.wait(10), 0)
                time.sleep(0.05)
                self.assertTrue(os.path.exists(os.path.join(d, "x.iq.json")))
            self.assert_stopped(r)
            self.assert_never_keyed(r)


class Guard(unittest.TestCase):
    """The last check before the socket refuses anything that could transmit."""

    def good(self):
        return bytearray(rb_rx.data_packet(0, [(0x00, bytes(4)), (0x04, bytes(4))]))

    def test_good_packets_pass(self):
        rb_rx.check_outgoing(bytes(self.good()))
        for p in (rb_rx.DISCOVER, rb_rx.START, rb_rx.STOP):
            rb_rx.check_outgoing(p)

    def test_refusals(self):
        def bad(offset, value):
            p = self.good()
            p[offset] = value
            return bytes(p)
        cases = {"mox frame 1": bad(11, 0x01), "mox frame 2": bad(523, 0x05),
                 "transmit audio": bad(20, 1), "transmit iq": bad(1031, 1),
                 "unlisted register": bad(11, 0x1E), "short": bytes(self.good()[:64]),
                 "start with mox": rb_rx.START[:11] + b"\x01" + rb_rx.START[12:]}
        for name, p in cases.items():
            with self.subTest(name), self.assertRaises(rb_rx.TransmitRefused):
                rb_rx.check_outgoing(p)

    def test_drive_and_pa_register_must_be_zero(self):
        with self.assertRaises(rb_rx.TransmitRefused):
            rb_rx.check_outgoing(rb_rx.data_packet(0, [(0x12, b"\0\x08\0\0"), (0x04, bytes(4))]))

    def test_no_option_for_mox_or_remote_host(self):
        h = subprocess.run([sys.executable, CLIENT, "--help"], capture_output=True, text=True).stdout.lower()
        for word in ("--mox", "--ptt", "--host", "--tx"):
            self.assertNotIn(word, h)


if __name__ == "__main__":
    unittest.main()
