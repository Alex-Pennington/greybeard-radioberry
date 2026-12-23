"""Tests of the transmit safety of rb_play.py and rb_tx_load.py, added after the review in docs/reviews/.

Everything runs against a simulated radio. It stays keyed until told otherwise, as the real one does.
To run the classes side by side:
for c in $(grep -oP '^class \\K\\w+' tools/test_rb_tx_safety.py); do python3 tools/test_rb_tx_safety.py $c & done; wait
"""
import json
import os
import signal
import subprocess
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_tx_load as tx  # noqa: E402
import test_rb_play_review as review  # noqa: E402

FAIL_3 = "echo x >> {n}\n[ $(wc -l < {n}) -gt 3 ] || exit 1\ntouch {cut}\n"
HANG = "echo x >> {n}\nexec sleep 100\n"


class Base(review.Base):
    def setUp(self):
        super().setUp()
        self.n = os.path.join(self.dir, "tries")

    def cut_script(self, body):
        return self.script(body.format(n=self.n, cut=self.cut))

    def tries(self):
        with open(self.n) as f:
            return len(f.readlines())

    def start_tool(self, radio, *extra, cut=None, patch="", tool="rb_play"):
        """As start(), for either program, with the terminal output in a file: a cutoff that goes on trying
        keeps the output open."""
        self.err = os.path.join(self.dir, "err")
        if tool == "rb_play":
            args = review.st.command(radio, self.dir, *extra)[2:]
        else:
            args = ["--port", str(radio.port), "--dummy-load-confirmed", "--tx-freq", "10000000", "--rx-freq", "9999000",
                    "--out", os.path.join(self.dir, "t.iq"), *extra]
        args += ["--cut-command", cut or f"touch {self.cut}"]
        with open(self.err, "w") as err:
            p = subprocess.Popen([sys.executable, "-c", f"import sys; sys.path.insert(0, {HERE!r}); import {tool} as tool, "
                                  f"rb_tx_load, rb_rx, os, time, subprocess\n{patch}\nsys.exit(tool.main())", *args],
                                 stdout=subprocess.DEVNULL, stderr=err)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def errors(self):
        with open(self.err) as f:
            return f.read()

    def kill_later(self, pid):
        self.addCleanup(lambda: os.path.exists(f"/proc/{pid}") and os.kill(pid, signal.SIGKILL))

    def until(self, test, seconds, why):
        end = time.monotonic() + seconds
        while not test():
            self.assertLess(time.monotonic(), end, why)
            time.sleep(0.02)


class CutFails(Base):
    """Finding 1, for both programs."""
    tool = "rb_play"

    def keyed(self, cut, patch=""):
        self.radio = self.new_radio()
        args = [self.iq(10)] if self.tool == "rb_play" else ["--key", "5"]
        p = self.start_tool(self.radio, *args, cut=self.cut_script(cut) if cut else None, tool=self.tool, patch=patch)
        self.wait_keyed(self.radio)
        self.pid = self.cutoff_pid(p)
        self.kill_later(self.pid)
        return p

    def cutoff_log(self):
        name = [f for f in os.listdir(self.dir) if f.endswith(".cutoff.log")]
        with open(os.path.join(self.dir, name[0])) as f:
            return f.read()

    def test_command_fails_three_times_then_works(self):
        p = self.keyed(FAIL_3)
        self.radio.silent = True                # so the unkeying cannot be confirmed
        self.assertEqual(p.wait(20), 5)
        self.assertTrue(os.path.exists(self.cut))
        self.assertEqual(self.tries(), 4)
        for text in (self.errors(), self.cutoff_log()):
            self.assertEqual(text.count("THE CUT COMMAND FAILED"), 3)
            self.assertIn("succeeded, try 4", text)
        if self.tool == "rb_play":
            log = self.log()
            self.assertEqual((log["cutoff"], log["cut_command_succeeded"], log["samples_after_cut"], log["exit_code"]),
                             ("fired", True, "stopped", 5))

    def test_command_fails_three_times_then_works_after_the_program_was_killed(self):
        p = self.keyed(FAIL_3)
        p.kill()
        self.until(lambda: os.path.exists(self.cut), 5, "not tried again")
        self.until(lambda: "succeeded, try 4" in self.cutoff_log(), 1, "not in the log")

    def test_command_hangs(self):
        p = self.keyed(HANG)
        self.radio.silent = True
        self.assertEqual(p.wait(20), 5)
        self.assertIn("cutoff FAILED", self.errors())
        self.assertIn("SWITCH OFF ITS POWER", self.errors())
        self.assertIn("no end within 2 s", self.cutoff_log())
        tries = self.tries()
        self.assertGreaterEqual(tries, 3)
        self.until(lambda: self.tries() > tries, 4, "it gave up when the program ended")
        if self.tool == "rb_play":
            self.assertTrue(self.log()["cutoff"].startswith("FAILED"))
            self.assertIs(self.log()["cut_command_succeeded"], False)

    def test_command_hangs_and_cannot_be_killed(self):
        """sudo runs as root, so the cutoff may not kill it."""
        p = self.keyed("echo x >> {n}\n[ $(wc -l < {n}) -ge 2 ] || exec sleep 30\ntouch {cut}\n", patch="""
def kill(self): raise PermissionError
subprocess.Popen.kill = kill""")
        p.kill()
        self.until(lambda: os.path.exists(self.cut), 5, "stuck on a command that it may not kill")

    def test_command_returns_0_while_samples_go_on_arriving(self):
        p = self.keyed("exit 0\n")
        p.send_signal(signal.SIGSTOP)           # the cutoff acts, the radio goes on
        time.sleep(1)
        p.send_signal(signal.SIGCONT)
        self.assertEqual(p.wait(20), 5)
        self.assertIn("samples from the radio: STILL ARRIVING. THE RADIO MAY STILL BE KEYED", self.errors())
        if self.tool == "rb_play":
            log = self.log()
            self.assertEqual((log["cut_command_succeeded"], log["samples_after_cut"]), (True, "STILL ARRIVING"))

    def test_samples_that_stop_are_reported(self):
        p = self.keyed(None)
        radio, cut = self.radio, self.cut

        def fpga():
            while not os.path.exists(cut) and not radio.quit:
                time.sleep(0.001)
            radio.silent = True
        threading.Thread(target=fpga, daemon=True).start()
        p.send_signal(signal.SIGSTOP)
        time.sleep(1)
        p.send_signal(signal.SIGCONT)
        self.assertEqual(p.wait(20), 5)
        self.assertIn("cutoff fired; samples from the radio: stopped", self.errors())
        self.assertNotIn("SWITCH OFF", self.errors())


class CutFailsTxLoad(CutFails):
    tool = "rb_tx_load"


class AfterACut(Base):
    """Finding 6, for both programs."""

    def test_refused_until_the_operator_says_restarted(self):
        radio = self.new_radio()
        with open(tx.cut_mark(radio.port), "w"):
            pass
        for tool, args in (("rb_play", [self.iq(0.3)]), ("rb_tx_load", ["--key", "0.3"])):
            with self.subTest(tool):
                self.assertEqual(self.start_tool(radio, *args, tool=tool).wait(20), 2)
                self.assertIn("--restarted-after-cut", self.errors())
                self.assertEqual(radio.heard_keyed, 0)
        self.assertEqual(self.start_tool(radio, "--restarted-after-cut", self.iq(0.3)).wait(20), 0, self.errors())
        self.assertGreater(radio.heard_keyed, 0)
        self.assertFalse(os.path.exists(tx.cut_mark(radio.port)))

    def test_rb_tx_load_does_not_key_when_the_samples_never_change(self):
        radio = self.new_radio(amplitude=0.0)
        self.assertEqual(self.start_tool(radio, "--key", "0.3", tool="rb_tx_load").wait(20), 2)
        self.assertIn("never change", self.errors())
        self.assertEqual(radio.heard_keyed, 0)


if __name__ == "__main__":
    unittest.main()
