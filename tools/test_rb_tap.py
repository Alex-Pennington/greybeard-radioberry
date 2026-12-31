#!/usr/bin/env python3
"""Tests for rb_tap.py. No radio. Frames come from a stand-in socket, except in EndToEnd, which needs root or
CAP_NET_RAW: rb_play.py against the simulated radio, recorded from the real loopback."""
import datetime
import glob
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_rx  # noqa: E402
import rb_tap  # noqa: E402
from test_rb_rx import FakeRadio  # noqa: E402

T0 = 1_800_000_000 * 10**9          # ns
STEP = 126 * 10**9 // 48000


def ip(source, to, payload):
    head = bytes([0x45, 0]) + struct.pack(">H", 28 + len(payload)) + bytes(5) + bytes([17]) + bytes(2) + bytes([127, 0, 0, 1] * 2)
    return head + struct.pack(">HHHH", source, to, 8 + len(payload), 0) + payload


def from_radio(seq, sim=FakeRadio.__new__(FakeRadio)):
    sim.tone, sim.rate, sim.amp, sim.key, sim.overload = 1233.0, 48000, 0.25, 1, False     # keyed: the key flag is up
    return FakeRadio.packet(sim, seq)


def to_radio(seq, mox):
    return rb_rx.data_packet(seq, [(0 | mox, bytes(4)), (4 | mox, bytes(4))])


def frame(source, to, payload, ns, pkttype=0):
    return ip(source, to, payload), [(socket.SOL_SOCKET, rb_tap.SO_TIMESTAMPNS, struct.pack("@qq", ns // 10**9, ns % 10**9))], \
        ("lo", 0x800, pkttype, 772, b"")


def session(start_ns, packets, lost=(), keyed=False, port=1024):
    """Frames of one session: the start packet, then the radio's packets and one to the radio for each."""
    yield frame(5000, port, rb_rx.START, start_ns)
    for k in range(packets):
        ns = start_ns + (k + 1) * STEP
        if k not in lost:
            yield frame(port, 5000, from_radio(k), ns)
        yield frame(5000, port, to_radio(k, int(keyed and k > 5)), ns + 1000)


class Sock:
    """As an AF_PACKET socket that gives these frames and then nothing; then it sets stop."""

    def __init__(self, frames, stop, drops=0):
        self.frames, self.stop, self.drops = iter(frames), stop, drops

    def settimeout(self, _):
        pass

    def recvmsg(self, *_):
        for data, ancillary, address in self.frames:
            return data, ancillary, 0, address
        self.stop.why = "SIGTERM"
        raise TimeoutError

    def getsockopt(self, level, name, size):
        return struct.pack("II", 100, self.drops)


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name
        self.file = os.path.join(d.name, "tap.bin")

    def record(self, frames, drops=0, **kw):
        stop = rb_tap.Stop()
        return rb_tap.record(Sock(frames, stop, drops), self.file, 1024, stop=stop, start_free=0, stop_free=0, **kw)


class Record(Base):
    def test_what_is_kept(self):
        others = [frame(1024, 5000, from_radio(0), T0, pkttype=rb_tap.PACKET_OUTGOING),        # the same packet, seen going out
                  frame(1025, 5000, from_radio(0), T0), frame(5000, 1025, to_radio(0, 1), T0),
                  frame(1024, 5000, b"\xef\xfe\x02".ljust(60, b"\0"), T0),                      # a discovery reply
                  (b"\x45" + bytes(40), [], ("lo", 0x800, 0, 772, b""))]
        report, code = self.record([*session(T0, 50, lost=(20, 21), keyed=True), *others], drops=7)
        self.assertEqual(code, 0, report)
        self.assertEqual({k: report[k] for k in ("result", "rx_packets", "tx_packets", "tx_keyed_packets", "kernel_drops",
                                                 "sequence_gaps", "missing_packets", "dropped_in_queue")},
                         dict(result="ok", rx_packets=48, tx_packets=51, tx_keyed_packets=44, kernel_drops=7,
                              sequence_gaps=1, missing_packets=2, dropped_in_queue=0))
        with open(self.file, "rb") as f:
            raw = f.read()
        self.assertEqual(len(raw), 48 * rb_tap.RECORD)
        self.assertEqual(raw[:rb_tap.RECORD], (T0 + STEP).to_bytes(8, "little") + from_radio(0))
        with open(self.file + ".tx", "rb") as f:
            tx = list(rb_tap.RECORD_TX.iter_unpack(f.read()))
        self.assertEqual(tx[0], (T0, 1, rb_tap.START_STOP, 0))                 # a start packet
        self.assertEqual(tx[1], (T0 + STEP + 1000, 0, rb_tap.DATA, 0))
        self.assertEqual(tx[-1][1:], (49, rb_tap.DATA, 1))
        with open(self.file + ".json") as f:
            side = json.load(f)
        self.assertEqual(side["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(side["first_packet_utc"][:10], datetime.datetime.fromtimestamp(T0 / 1e9, datetime.timezone.utc).date().isoformat())

    def test_nothing_is_written_over(self):
        for name in (self.file, self.file + ".tx", self.file + ".json"):
            with self.subTest(name):
                with open(name, "w") as f:
                    f.write("x")
                report, code = self.record(session(T0, 20))
                self.assertEqual(code, 2)
                self.assertIn("exists", report["result"])
                self.assertEqual(os.listdir(self.dir), [os.path.basename(name)])
                os.unlink(name)

    def test_little_room(self):
        stop = rb_tap.Stop()
        report, code = rb_tap.record(Sock([], stop), self.file, stop=stop, start_free=1e18)
        self.assertEqual((code, os.listdir(self.dir)), (2, []), report)
        stop = rb_tap.Stop()

        def slowly():
            for f in session(T0, 2000):
                time.sleep(0.001)
                yield f
        report, code = rb_tap.record(Sock(slowly(), stop), self.file, stop=stop, start_free=0, stop_free=1e18)
        self.assertEqual(code, 2)
        self.assertIn("less than", report["result"])
        self.assertLess(report["rx_packets"], 2000)

    def test_a_full_queue_is_counted(self):
        report, code = self.paused_disk(600, 0.5, queue_packets=100)
        self.assertGreater(report["dropped_in_queue"], 400)
        self.assertEqual(os.path.getsize(self.file) // rb_tap.RECORD + os.path.getsize(self.file + ".tx") // rb_tap.RECORD_TX.size,
                         report["rx_packets"] + report["tx_packets"] - report["dropped_in_queue"])

    def paused_disk(self, packets, seconds, **kw):
        real = open

        class Slow:
            def __init__(self, f):
                self.f, self.paused = f, False

            def write(self, data):
                if not self.paused:
                    self.paused = True
                    time.sleep(seconds)
                return self.f.write(data)

            def __getattr__(self, name):
                return getattr(self.f, name)

        def slow(path, mode="r", *a, **k):
            f = real(path, mode, *a, **k)
            return Slow(f) if path == self.file and mode == "xb" else f
        with mock.patch("builtins.open", slow):
            return self.record(session(T0, packets), **kw)

    def test_a_10_s_disk_pause_loses_nothing_and_memory_stays_small(self):
        """In a process of its own, which has not imported NumPy, like the real one."""
        program = f"""
import sys, json; sys.path.insert(0, {HERE!r})
import test_rb_tap as t
c = t.Record(); c.dir, c.file = {self.dir!r}, {self.file!r}
import rb_tap
def frames():
    r = t.from_radio(0)                                     # made once: NumPy is the test's, not the tap's
    for k in range(381 * 11):
        yield t.frame(1024, 5000, r[:4] + k.to_bytes(4, "big") + r[8:], t.T0 + k * t.STEP)
        yield t.frame(5000, 1024, t.to_radio(k, 1), t.T0 + k * t.STEP)
t.session = lambda *a, **kw: frames()
report, code = c.paused_disk(0, 10)
print(json.dumps(report))
"""
        out = subprocess.run([sys.executable, "-c", program], capture_output=True, text=True, timeout=60, check=True).stdout
        report = json.loads(out)
        self.assertEqual((report["rx_packets"], report["tx_keyed_packets"], report["dropped_in_queue"]), (4191, 4191, 0))
        self.assertEqual(os.path.getsize(self.file), 4191 * rb_tap.RECORD)
        self.assertLess(report["peak_memory_mb"], 60)

    def test_it_never_sends(self):
        with open(os.path.join(HERE, "rb_tap.py")) as f:
            source = f.read()
        for word in (".send", "hold_radio(", "AF_INET"):
            self.assertNotIn(word, source)

    def test_root_is_given_up_with_its_groups(self):
        done = []
        with mock.patch.object(os, "geteuid", lambda: 0), mock.patch.object(os, "initgroups", lambda *a: done.append(("g", a))), \
                mock.patch.object(os, "setgid", lambda g: done.append(("gid", g))), \
                mock.patch.object(os, "setuid", lambda u: done.append(("uid", u))), \
                mock.patch.object(rb_tap.pwd, "getpwuid", lambda u: mock.Mock(pw_name="radio")):
            rb_tap.drop_privileges({"SUDO_UID": "1000", "SUDO_GID": "1001"})
        self.assertEqual(done, [("g", ("radio", 1001)), ("gid", 1001), ("uid", 1000)])
        with mock.patch.object(os, "setuid", side_effect=AssertionError):
            rb_tap.drop_privileges({})


class Convert(Base):
    def write(self, *sessions):
        report, code = self.record([f for s in sessions for f in s])
        self.assertEqual(code, 0, report)

    def test_sessions(self):
        ns = T0 + np.arange(300) * STEP
        seq = np.r_[np.arange(100), np.arange(100), np.arange(100)].astype(np.uint32)
        self.assertEqual(rb_tap.sessions(ns, seq, []), [(0, 100), (100, 200), (200, 300)])
        # Numbers that go on are told apart by the start packet.
        seq = np.arange(300).astype(np.uint32)
        self.assertEqual(rb_tap.sessions(ns, seq, [int(ns[150]) - 5]), [(0, 150), (150, 300)])
        # One old packet is not a new session, and is left out of the samples.
        seq = np.r_[np.arange(200, 300), 250, np.arange(300, 400)].astype(np.uint32)
        ns = T0 + np.arange(len(seq)) * STEP
        self.assertEqual(len(rb_tap.sessions(ns, seq, [])), 1)
        keep, position = rb_tap.timeline(seq)
        self.assertEqual((int((~keep).sum()), position.tolist()), (1, list(range(200))))

    def test_decode_is_that_of_the_receiver(self):
        packets = []
        rng = np.random.default_rng(3)
        for k in range(5):
            p = bytearray(from_radio(k))
            p[11] = p[523] = 0
            p[16:520], p[528:] = rng.bytes(504), rng.bytes(504)
            packets.append(bytes(p))
        rx = rb_rx.Receiver.__new__(rb_rx.Receiver)
        rx.expected, rx.packets, rx.samples, rx.first_sample, rx.varied, rx.last_sample = None, 0, 0, None, False, None
        rx.clipped = rx.overloads = rx.changed_at = 0
        rx.sum_sq, rx.first_at = 0.0, None
        want = np.concatenate([rx.accept(p) for p in packets])
        got = rb_tap.decode(np.frombuffer(b"".join(packets), np.uint8).reshape(-1, 1032))
        np.testing.assert_array_equal(got, want)

    def test_the_last_session_becomes_a_recording(self):
        start = T0 + 20 * 10**9
        self.write(session(T0, 400), session(start, 48000 * 8 // 126, lost=range(1000, 1003), keyed=True))
        out = os.path.join(self.dir, "out")
        report, code = rb_tap.convert(self.file, out, 10.0)
        self.assertEqual(code, 0, report)
        packets = 48000 * 8 // 126
        self.assertEqual((report["sessions_found"], report["samples"], report["gap_count"], report["gap_samples_known"]),
                         (2, packets * 126, 1, 378))
        names = sorted(glob.glob(os.path.join(out, "*.cs24_32")))
        self.assertEqual(len(names), 1)
        x = np.fromfile(names[0], "<i4").reshape(-1, 2)
        np.testing.assert_array_equal(x[:126], rb_tap.decode(np.frombuffer(from_radio(0), np.uint8).reshape(1, -1)))
        self.assertFalse(x[1000 * 126:1003 * 126].any())
        self.assertTrue(x[1003 * 126:1004 * 126].any())
        with open(names[0] + ".json") as f:
            side = json.load(f)
        self.assertEqual((side["mirrored"], side["audio_offset_hz"], side["rate"], side["format"], side["source"]["sessions_found"],
                          side["source"]["missing_packets"]), (True, 0, 48000, "cs24_32", 2, 3))
        self.assertEqual(side["gaps"][0]["sample"], 1000 * 126)
        # The times are those of the recording, not of the conversion.
        began = datetime.datetime.fromisoformat(side["start_utc"]).timestamp()
        self.assertAlmostEqual(began, start / 1e9, delta=0.05)
        with wave.open(glob.glob(os.path.join(out, "*.wav"))[0]) as w:
            self.assertEqual(w.getnframes(), packets * 126)
        with open(glob.glob(os.path.join(out, "*.wav.json"))[0]) as f:
            self.assertEqual(json.load(f)["offset_hz"], 0)
        again, code = rb_tap.convert(self.file, out)
        self.assertEqual(code, 2, again)


def may_listen():
    try:
        rb_tap.open_socket().close()
    except (PermissionError, AttributeError) as e:
        return str(e)
    return None


class EndToEnd(Base):
    @unittest.skipIf(may_listen(), "recording from loopback needs root or CAP_NET_RAW")
    def test_a_real_player_and_the_real_loopback(self):
        import rb_play_selftest as st
        from test_rb_tx_load import end_cutoffs_later, keyed
        end_cutoffs_later(self, self.dir)
        radio = st.LoadRadio()
        radio.start()
        self.addCleanup(lambda: (setattr(radio, "quit", True), radio.join()))
        if os.geteuid() == 0 and os.environ.get("SUDO_UID"):        # the tap drops to this user, who must be able to write
            os.chown(self.dir, int(os.environ["SUDO_UID"]), int(os.environ["SUDO_GID"]))
        tap = subprocess.Popen([sys.executable, os.path.join(HERE, "rb_tap.py"), "record", "--out", self.file, "--port",
                                str(radio.port)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (tap.kill(), tap.wait()))
        self.assertIn("recording", tap.stderr.readline())
        wav = os.path.join(self.dir, "a.wav")
        st.write_wav(wav, 3)
        player = subprocess.run(st.command(radio, self.dir, wav, "--peak", "0.1"), capture_output=True, text=True, timeout=60)
        self.assertEqual(player.returncode, 0, player.stderr)
        time.sleep(0.5)
        tap.terminate()
        out, err = tap.communicate(timeout=20)
        self.assertEqual(tap.returncode, 0, out + err)
        report = json.loads(out)
        self.assertEqual((report["kernel_drops"], report["dropped_in_queue"], report["missing_packets"]), (0, 0, 0))
        time.sleep(0.2)
        sent = list(radio.received)
        self.assertEqual(report["tx_keyed_packets"], sum(map(keyed, sent)))
        self.assertGreater(report["tx_keyed_packets"], 1100)
        owner = os.stat(self.file).st_uid
        self.assertEqual(owner, int(os.environ.get("SUDO_UID", os.getuid())) if os.geteuid() == 0 else os.getuid())
        ns, seq, starts = rb_tap.load(self.file)
        found = rb_tap.sessions(ns, seq, starts)
        self.assertEqual((len(starts), len(found)), (2, 2))              # warm-up, then the player's
        made, code = rb_tap.convert(self.file, os.path.join(self.dir, "out"))
        self.assertEqual(code, 0, made)
        first, end = found[-1]
        self.assertEqual(made["samples"], (end - first) * 126)
        self.assertGreater(made["samples"], 3 * 48000)
        self.assertEqual(made["gap_count"], 0)


if __name__ == "__main__":
    unittest.main()
