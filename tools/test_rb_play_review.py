"""Faults found in rb_play.py by the safety review docs/reviews/2026-12-23-rb-play-safety.md.

Each test states what a safe player would do, so it FAILS while the fault is there. The number in its name is the
finding's number in the report. Everything runs against a simulated radio; no real radio is opened.

rb_play.py is not on main yet. Point RB_PLAY_TOOLS at the tools folder of a checkout that has it:
    RB_PLAY_TOOLS=/path/to/tools python3 tools/test_rb_play_review.py
"""
import glob
import json
import os
import resource
import signal
import subprocess
import sys
import tempfile
import time
import unittest

import numpy as np

TOOLS = os.environ.get("RB_PLAY_TOOLS", os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, TOOLS)
if not os.path.exists(os.path.join(TOOLS, "rb_play.py")):
    raise unittest.SkipTest("rb_play.py is not here: set RB_PLAY_TOOLS")
import rb_play  # noqa: E402
import rb_play_selftest as st  # noqa: E402
import rb_rx  # noqa: E402
from test_rb_tx_load import keyed  # noqa: E402

PREFIX = "import sys; sys.path.insert(0, %r); import rb_play, time, os\n" % TOOLS


class Radio(st.LoadRadio):
    """Like the real host program, it stays as it was last told: keyed until it takes an unkeyed packet.
    deaf_after: takes no more packets after this many keyed ones, but goes on sending samples.
    die_at_unkey: hangs just before the first unkeyed packet, and sends nothing more."""

    def __init__(self, deaf_after=None, die_at_unkey=False, **kw):
        self.heard_keyed, self.deaf_after, self.die_at_unkey, self.peak = 0, deaf_after, die_at_unkey, 0
        super().__init__(**kw)
        self.start()

    def look(self, p):
        if self.deaf_after is not None and self.heard_keyed >= self.deaf_after:
            return
        if self.die_at_unkey and self.keyed and p[:4] == b"\xef\xfe\x01\x02" and not keyed(p):
            self.silent = True
            return
        if keyed(p):
            self.heard_keyed += 1
            v = np.frombuffer(p[16:520] + p[528:], ">i2").reshape(-1, 4)[:, 2:].astype(float)
            self.peak = max(self.peak, np.hypot(*v.T).max() / 32767)
        super().look(p)


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(d.cleanup)
        # A cutoff never gives up, and its cut command fails once the folder is gone.
        self.addCleanup(subprocess.run, ["pkill", "-9", "-f", d.name])
        self.dir, self.cut = d.name, os.path.join(d.name, "cut")

    def new_radio(self, **kw):
        r = Radio(**kw)
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        return r

    def iq(self, seconds=0.5, amp=0.5, name="x.iq", kind="ci16_le"):
        path = os.path.join(self.dir, name)
        st.write_iq(path, amp * np.exp(2j * np.pi / 48 * np.arange(int(seconds * 48000))), kind)
        return path

    def start(self, radio, *extra, cut=None, patch=""):
        c = st.command(radio, self.dir, "--cut-command", cut or f"touch {self.cut}", *extra)
        p = subprocess.Popen([sys.executable, "-c", PREFIX + patch + "\nsys.exit(rb_play.main())", *c[2:]],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: (p.kill(), p.communicate()))
        return p

    def wait_keyed(self, radio, packets=120):
        end = time.monotonic() + 15
        while radio.heard_keyed < packets:
            self.assertLess(time.monotonic(), end, "never keyed")
            time.sleep(0.01)

    def log(self):
        with open(sorted(glob.glob(os.path.join(self.dir, "rb_play_*.json")))[-1]) as f:
            return json.load(f)

    def cutoff_pid(self, p):
        with open(f"/proc/{p.pid}/task/{p.pid}/children") as f:
            return int(f.read().split()[0])

    def script(self, body):
        path = os.path.join(self.dir, "cut.sh")
        with open(path, "w") as f:
            f.write("#!/bin/sh\n" + body)
        os.chmod(path, 0o755)
        return path

    def assert_cut_within(self, seconds, why):
        end = time.monotonic() + seconds
        while time.monotonic() < end and not os.path.exists(self.cut):
            time.sleep(0.02)
        self.assertTrue(os.path.exists(self.cut), why)


class StaysKeyed(Base):
    def test_01_failed_cut_command_is_tried_again(self):
        radio = self.new_radio()
        n = os.path.join(self.dir, "tries")
        p = self.start(radio, self.iq(10), cut=self.script(f"echo x >> {n}\n[ $(wc -l < {n}) -ge 2 ] || exit 1\n"
                                                           f"touch {self.cut}\n"))
        self.wait_keyed(radio)
        p.kill()
        self.assert_cut_within(4, "the cut command failed once and was never tried again: keyed for good")

    def test_01_failed_cut_command_is_not_logged_as_fired(self):
        radio = self.new_radio()
        p = self.start(radio, self.iq(10), cut="false")
        self.wait_keyed(radio)
        pid = self.cutoff_pid(p)
        self.addCleanup(lambda: os.path.exists(f"/proc/{pid}") and os.kill(pid, signal.SIGKILL))
        radio.silent = True
        self.assertEqual(p.wait(20), 5)
        self.assertNotEqual(self.log()["cutoff"], "fired", "the command failed, the log says that it cut")

    def test_01_hanging_cut_command_is_given_up_and_tried_again(self):
        radio = self.new_radio()
        n = os.path.join(self.dir, "tries")
        p = self.start(radio, self.iq(10), cut=self.script(f"echo x >> {n}\n[ $(wc -l < {n}) -ge 2 ] || exec sleep 8\n"
                                                           f"touch {self.cut}\n"))
        self.wait_keyed(radio)
        p.kill()
        self.assert_cut_within(6, "the cut command hung and nothing else was tried")

    def test_02_unkeying_is_confirmed_by_more_than_received_samples(self):
        radio = self.new_radio(deaf_after=100)
        p = self.start(radio, self.iq(0.5))
        p.communicate(timeout=20)
        self.assertTrue(radio.keyed)
        told = self.log().get("unkey_confirmed") is False
        self.assertTrue(p.returncode or os.path.exists(self.cut) or told,
                        "exit code 0, no cut and no warning, but the radio never took an unkeyed packet")

    def test_03_paused_cutoff_still_cuts_once_the_player_wants_it(self):
        radio = self.new_radio(die_at_unkey=True)   # so the unkeying cannot be confirmed
        p = self.start(radio, self.iq(10))
        self.wait_keyed(radio)
        pid = self.cutoff_pid(p)
        self.addCleanup(lambda: os.path.exists(f"/proc/{pid}") and os.kill(pid, signal.SIGKILL))
        os.kill(pid, signal.SIGSTOP)
        p.wait(25)
        self.assert_cut_within(1, "the player ended without waking the cutoff that it needed")

    # test_04_both_processes_killed is gone: with both processes dead no program is left to cut, so no change to the
    # player can pass it. In its place, class BothDead in test_rb_tx_safety.py tests the systemd unit, which cuts
    # from outside, and the refusal of more than 60 s of key time without an external cutoff.


class TooMuchPower(Base):
    def test_05_file_changed_while_playing_cannot_exceed_peak(self):
        radio = self.new_radio()
        path = self.iq(8, amp=0.05, kind="cf32_le")
        p = self.start(radio, path, "--peak", "0.1")
        self.wait_keyed(radio)
        with open(path, "r+b") as f:                # same size, in place
            f.write(np.full(8 * 48000, 0.5, "<c8").tobytes())
        p.communicate(timeout=20)
        self.assertLess(radio.peak, 0.101, "sent more than --peak")

    def test_06_no_key_up_after_the_cutoff_fired(self):
        radio = self.new_radio()
        p = self.start(radio, self.iq(10))
        self.wait_keyed(radio)
        p.kill()
        self.assert_cut_within(2, "")
        os.unlink(os.path.join(self.dir, "rest"))   # stands for having waited
        radio.heard_keyed = 0
        p = self.start(radio, self.iq(0.3))
        p.communicate(timeout=20)
        self.assertEqual(radio.heard_keyed, 0, "keyed a radio whose FPGA was reset and not reloaded")

    def test_06_no_key_up_when_the_fpga_sends_only_zeros(self):
        radio = self.new_radio(amplitude=0.0)
        self.start(radio, self.iq(0.3)).communicate(timeout=20)
        self.assertEqual(radio.heard_keyed, 0, "keyed a radio whose samples are all zero")


class Limits(Base):
    def test_07_one_player_at_a_time_whatever_the_state_file(self):
        radio = self.new_radio()
        self.start(radio, self.iq(6))
        self.wait_keyed(radio)
        p = self.start(radio, self.iq(0.3, name="y.iq"), "--state", os.path.join(self.dir, "other"))
        _, err = p.communicate(timeout=20)
        self.assertIn("another rb_play is running", err)

    def test_07_one_player_at_a_time_when_the_state_file_was_deleted(self):
        radio = self.new_radio()
        self.start(radio, self.iq(6))
        self.wait_keyed(radio)
        os.unlink(os.path.join(self.dir, "rest"))
        _, err = self.start(radio, self.iq(0.3, name="y.iq")).communicate(timeout=20)
        self.assertIn("another rb_play is running", err)

    def test_08_full_disk_does_not_lose_the_rest_period(self):
        path = os.path.join(self.dir, "r")
        r = rb_play.Rest(path, 0.5)
        r.book(3600)
        soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, hard))        # every write to a file fails, as on a full disk
        try:
            r.book(3600)
        except OSError:
            pass
        try:
            r.f.close()
        except OSError:
            pass
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        r = rb_play.Rest(path, 0.5)
        self.addCleanup(r.f.close)
        self.assertGreater(r.seconds_left(), 3500, "an hour of rest was lost")

    def test_09_all_files_together_are_limited(self):
        radio = self.new_radio()
        p = self.start(radio, *[self.iq(0.6, name=f"{i}.iq") for i in range(4)], "--max-key-seconds", "1")
        p.communicate(timeout=30)
        self.assertLess(radio.heard_keyed * 126 / 48000, 1.1, "keyed longer in all than --max-key-seconds")


class Signal(Base):
    def test_10_underrun_is_reported_while_it_plays(self):
        radio = self.new_radio()
        p = self.start(radio, self.iq(10))
        self.wait_keyed(radio)
        for _ in range(3):
            p.send_signal(signal.SIGSTOP)
            time.sleep(0.15)
            p.send_signal(signal.SIGCONT)
            time.sleep(0.4)
        os.set_blocking(p.stderr.fileno(), False)
        self.assertIsNone(p.poll())
        self.assertIn("underrun", os.read(p.stderr.fileno(), 9999).decode() if rb_play.select.select(
            [p.stderr], [], [], 0)[0] else "", "three gaps in the signal and not a word until the end")

    def test_11_slow_drift_of_the_receive_delay_does_not_overfill_the_radio(self):
        """The shortest receive delay jumps up by 2 ms, then comes back by 0.5 ms a second, every 6 s: a computer
        that gets busy at once and calms down slowly. No sample is lost, but each jump is counted as a loss."""
        import test_rb_play as author

        class Drift(author.VirtualRadio):
            def receive(self, wait):
                late = 0.0005 + max(0.0, 0.002 - 0.0005 * (self.t % 6))
                due = 1.0 + (self.n + 1) * 126 / 48000 + late
                if due > self.t + wait:
                    self.t += wait
                    return []
                self.t = max(self.t, due)
                self.n, self.seq = self.n + 1, self.seq + 1
                return [b"\xef\xfe\x01\x06" + (self.seq - 1).to_bytes(4, "big") + self.body]
        path = os.path.join(self.dir, "x.iq")
        st.write_iq(path, np.full(48000, 0.5 + 0j))
        os.truncate(path, 300 * 48000 * 4)
        source = rb_play.Source(path)
        self.addCleanup(source.f.close)
        source.peak, source.report = 0.6, {}
        source.set_level(None)
        radio = Drift(0)
        player = author.VirtualPlayer(radio)
        player.play(source, rb_play.planned_seconds(source))
        self.assertEqual(radio.fpga.overruns, 0, f"the radio dropped samples; the player reports {player.figures()}")


class Options(Base):
    def test_12_the_confirmation_covers_the_amplifier(self):
        text = subprocess.run([sys.executable, st.PLAYER, "--help"], capture_output=True, text=True).stdout
        part = text.split("--dummy-load-confirmed")[-1].split("--tx-freq")[0]
        self.assertIn("amplifier", part)

    def test_13_a_run_without_a_real_cutoff_says_so(self):
        radio = self.new_radio()
        p = self.start(radio, self.iq(0.3), cut="true")
        _, err = p.communicate(timeout=20)
        self.assertTrue("cut" in err or "cut_command" in self.log(), "the cutoff was switched off and nothing shows it")


if __name__ == "__main__":
    unittest.main()
