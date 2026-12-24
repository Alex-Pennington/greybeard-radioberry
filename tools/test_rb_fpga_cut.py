"""What a cut or unloaded FPGA looks like to the programs, against a simulated radio.

Seen on the real radio while receiving: every sample became -1, and 46 ms later its key flag read as active (C0=0x17).
Nothing was keyed. Which of the two comes first is not fixed, so both orders are tried here.
"""
import json
import os
import signal
import struct
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_rx  # noqa: E402
import test_rb_play_review as review  # noqa: E402
import test_rb_rx as rx_tests  # noqa: E402
from test_rb_tx_safety import Base  # noqa: E402

SAID = "the FPGA was cut or is not loaded"


def ones(seq, c0):
    frame = b"\x7f\x7f\x7f" + bytes([c0]) + b"\xff" * 508
    return b"\xef\xfe\x01\x06" + struct.pack(">I", seq) + frame * 2


def flagged(p, c0=0x17):
    p = bytearray(p)
    p[11] = p[523] = c0
    return bytes(p)


class Receive(rx_tests.ClientRun):
    def run_with(self, packet, expect):
        """Run rb_rx.py with a radio whose packets are made by packet(real, seq)."""
        class Custom(rx_tests.FakeRadio):
            def packet(self, seq):
                return packet(super().packet, seq)
        r = Custom()
        r.start()
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        meta, iq, p = self.run_client(r, expect=expect)
        self.assert_stopped(r)
        self.assert_never_keyed(r)
        return meta, iq, p.stderr

    def test_as_seen_on_the_real_radio(self):
        meta, iq, err = self.run_with(lambda real, n: real(n) if n < 100 else ones(n, 0 if n < 118 else 0x17), 2)
        self.assertIn(SAID, err)
        self.assertNotIn("input active", err)
        self.assertEqual(meta["samples_at_end"], "all -1")
        self.assertIn(SAID, meta["result"])
        self.assertEqual(len(iq), 118 * 126)
        self.assertTrue((iq[100 * 126:] == -1).all())

    def test_the_flag_comes_first_or_in_the_middle_of_a_packet(self):
        half = lambda real, n: flagged(real(n)[:700] + ones(n, 0x17)[700:])  # noqa: E731
        for packet in (lambda real, n: real(n) if n < 100 else flagged(real(n)) if n < 110 else ones(n, 0x17),
                       lambda real, n: real(n) if n < 100 else half(real, n) if n == 100 else ones(n, 0x17)):
            self.assertIn(SAID, self.run_with(packet, 2)[2])

    def test_never_loaded(self):
        for c0 in (0x17, 0xFF, 0):
            with self.subTest(c0):
                meta, _, _ = self.run_with(lambda real, n: ones(n, c0), 2)
                self.assertRegex(meta["samples_at_end"], "all -1|constant for the last 1")

    def test_a_real_key_input_still_counts(self):
        for packet in (lambda real, n: flagged(real(n), 0x17 if n >= 100 else 0),
                       lambda real, n: flagged(real(n), 1 if n == 100 else 0)):     # also a short one
            meta, _, err = self.run_with(packet, 3)
            self.assertIn("key or PTT input active", err)
            self.assertEqual(meta["samples_at_end"], "changing")


for _name in dir(rx_tests.ClientRun):                      # the inherited tests run in test_rb_rx.py
    if _name.startswith("test_"):
        setattr(Receive, _name, None)


class Transmit(Base):
    def run_with(self, packet, tool, seconds):
        """Run a transmit program with a radio whose packets are made by packet(radio, real, seq)."""
        class Custom(review.Radio):
            def packet(self, seq):
                return packet(self, super().packet, seq)
        r = Custom()
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        args = [self.iq(seconds)] if tool == "rb_play" else ["--key", str(seconds)]
        return r, self.start_tool(r, *args, tool=tool).wait(20)

    def each(self, test):
        for tool in ("rb_play", "rb_tx_load"):
            for c0 in (0x17, 0xFF, 0):
                with self.subTest(tool=tool, c0=c0):
                    self.setUp()                # an empty directory
                    test(tool, c0)

    def assert_nothing_claimed(self, tool, code):
        """The cutoff acted, and nobody said that the radio had unkeyed."""
        self.assertEqual(code, 5, self.errors())
        self.assertTrue(os.path.exists(self.cut))
        # The samples were -1 before the cut, so they show nothing about it.
        self.assertIn("cutoff fired; samples from the radio: all -1 already before the cut. THE RADIO MAY STILL BE KEYED",
                      self.errors())
        if tool == "rb_play":
            self.assertIs(self.log()["unkey_confirmed"], False)
            self.assertIn(SAID, self.log()["unkey_reason"])

    def test_gone_while_keyed(self):
        """This radio does not show its key, so not one packet may be counted as showing it."""
        def test(tool, c0):
            _, code = self.run_with(lambda radio, real, n: ones(n, c0) if radio.heard_keyed > 150 else real(n), tool, 1.5)
            self.assert_nothing_claimed(tool, code)
            if tool == "rb_play":
                self.assertEqual(self.log()["key_reported_packets"], 0)
                self.assertLess(self.log()["keyed_seconds"], 1.3)            # it does not play on into nothing
        self.each(test)

    def test_gone_at_the_moment_of_unkeying(self):
        """This radio shows its key. That the flag has gone then does not come from unkeying."""
        def test(tool, c0):
            def packet(radio, real, n):
                radio.was_keyed = getattr(radio, "was_keyed", False) or radio.keyed
                return flagged(real(n), 1) if radio.keyed else ones(n, c0) if radio.was_keyed else real(n)
            self.assert_nothing_claimed(tool, self.run_with(packet, tool, 0.5)[1])
        self.each(test)

    def test_a_cut_that_makes_the_samples_constant_still_counts(self):
        """The cutoff acts first, and the -1 come from its cut: that does show that the cut worked."""
        for tool in ("rb_play", "rb_tx_load"):
            with self.subTest(tool):
                self.setUp()
                class Custom(review.Radio):
                    def packet(radio, seq):
                        return ones(seq, 0x17) if os.path.exists(self.cut) else super().packet(seq)
                r = Custom()
                self.addCleanup(lambda r=r: (setattr(r, "quit", True), r.join()))
                p = self.start_tool(r, *([self.iq(5)] if tool == "rb_play" else ["--key", "5"]), tool=tool)
                self.wait_keyed(r)
                p.send_signal(signal.SIGSTOP)
                self.until(lambda: os.path.exists(self.cut), 3, "no cut")
                time.sleep(0.3)
                p.send_signal(signal.SIGCONT)
                self.assertEqual(p.wait(20), 5, self.errors())
                self.assertIn("cutoff fired; samples from the radio: constant", self.errors())
                self.assertNotIn("SWITCH OFF", self.errors())

    def test_gone_before_key_up(self):
        def packet(radio, real, n):
            started = list(radio.received).count(rb_rx.START)
            return ones(n, 0x17) if started > (tool == "rb_play") else real(n)      # the player's second session
        for tool in ("rb_play", "rb_tx_load"):
            with self.subTest(tool):
                radio, code = self.run_with(packet, tool, 0.3)
                self.assertEqual((code, radio.heard_keyed), (2, 0), self.errors())
                self.assertIn(SAID, self.errors())
                self.assertNotIn("input active", self.errors())

    def test_an_ordinary_end_is_still_confirmed(self):
        for tool in ("rb_play", "rb_tx_load"):
            with self.subTest(tool):
                _, code = self.run_with(lambda radio, real, n: flagged(real(n), int(radio.keyed)), tool, 0.4)
                self.assertEqual(code, 0, self.errors())
                self.assertFalse(os.path.exists(self.cut))
        with open(os.path.join(self.dir, "t.iq.json")) as f:
            self.assertIs(json.load(f)["unkey_confirmed"], True)


if __name__ == "__main__":
    unittest.main()
