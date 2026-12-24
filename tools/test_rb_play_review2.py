"""Faults found by the second safety review, docs/reviews/2026-12-23-rb-play-safety-2.md.

Each test states what a safe program would do, so it FAILS while the fault is there. The number in its name is the
finding's number in the report. Everything runs against a simulated radio; no real radio is opened, and no real
sudo or pinctrl is run. Run: python3 tools/test_rb_play_review2.py
"""
import json
import os
import pty
import re
import select
import signal
import subprocess
import sys
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_tx_load as tx  # noqa: E402
import test_rb_play_review as review  # noqa: E402
import test_rb_tx_safety as safety  # noqa: E402

FAILS = "echo x >> {n}\nexit 1\n"


class Base(safety.Base):
    def keyed_player(self, radio, *extra, seconds=10, **kw):
        p = self.start_tool(radio, self.iq(seconds), *extra, **kw)
        self.wait_keyed(radio)
        self.kill_later(self.cutoff_pid(p))
        return p


class CutoffCannotWork(Base):
    def test_01_a_password_typed_a_moment_ago_is_not_permission_for_the_cutoff(self):
        """sudo remembers a password per terminal session. The cutoff runs in a session of its own, where it does not
        count. This stand-in for sudo knows only the session of the player, and forgets with -k, as the real one does."""
        folder = os.path.join(self.dir, "bin")
        os.mkdir(folder)
        with open(os.path.join(folder, "sudo"), "w") as f:
            f.write("#!/bin/sh\ncase \" $* \" in *' -k '*) exit 1;; esac\n"
                    f"[ \"$(cut -d' ' -f6 /proc/$$/stat)\" = {os.getsid(0)} ] || exit 1\n"
                    f"case \" $* \" in *' -l '*) exit 0;; esac\ntouch {self.cut}\n")
        os.chmod(f.name, 0o755)
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(10), cut=tx.CUT,
                            patch=f"os.environ['PATH'] = {folder!r} + ':' + os.environ['PATH']")
        self.until(lambda: p.poll() is not None or radio.heard_keyed > 120, 15, "neither refused nor keyed")
        if p.poll() is None:                    # it keyed: show what the cutoff is worth
            self.kill_later(self.cutoff_pid(p))
            p.kill()
            time.sleep(2)
            self.assertTrue(os.path.exists(self.cut), "the check passed, it keyed, and the cutoff cannot run sudo: "
                            "keyed for good after a kill -9. The program said: " + self.errors())
        self.assertEqual(p.returncode, 2, self.errors())

    def test_04_rb_tx_load_checks_the_cut_command_before_key_up(self):
        radio = self.new_radio()
        p = self.start_tool(radio, "--key", "0.3", tool="rb_tx_load", cut="/no/such/command")
        code = p.wait(20)
        self.assertEqual((code, radio.heard_keyed), (2, 0), "it keyed with a cutoff that cannot work")


class Procedure(Base):
    def test_02_killing_the_player_by_its_name_leaves_the_cutoff_alive(self):
        """Step 4 of the first steps says "kill -9" and no more. The cutoff has the same command line as the player."""
        radio = self.new_radio()
        c = [sys.executable, os.path.join(HERE, "rb_play.py"), *review.st.command(radio, self.dir, self.iq(10))[2:],
             "--cut-command", f"touch {self.cut}"]
        p = subprocess.Popen(c, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.until(lambda: radio.heard_keyed > 120, 15, "never keyed", errors=lambda: "")
        subprocess.run(["pkill", "-9", "-f", f"rb_play.py.*{re.escape(self.dir)}"])     # this test's player only
        p.wait(5)
        self.assert_cut_within(2, "pkill -9 -f rb_play.py killed the cutoff too: keyed for good")

    def test_03_rb_rx_shows_that_the_samples_stopped_changing(self):
        """Step 1 rests on this: the samples must stop or turn constant after the cut command."""
        radio = self.new_radio()
        real, still = radio.packet, radio.packet(0)[8:]
        began = time.monotonic()
        noise = bytearray(still)

        def packet(seq):
            if time.monotonic() - began > 1.5:
                return real(seq)[:8] + still
            noise[20] = seq % 100
            return real(seq)[:8] + bytes(noise)
        radio.packet = packet
        p = subprocess.run([sys.executable, os.path.join(HERE, "rb_rx.py"), "--freq", "10000000", "--port", str(radio.port),
                            "--seconds", "4", "--out", os.path.join(self.dir, "r")], capture_output=True, text=True, timeout=20)
        said = json.loads(p.stdout)
        self.assertTrue(p.returncode or "constant" in p.stdout + p.stderr or "chang" in p.stdout + p.stderr,
                        f"half of the recording is one constant sample; exit code 0, result {said['result']!r}")

    def test_05_the_commands_of_the_manual_can_be_run(self):
        for name in ("rb_play.py", "rb_play_selftest.py", "rb_rx.py", "rb_tx_load.py"):
            with self.subTest(name):
                self.assertTrue(os.stat(os.path.join(HERE, name)).st_mode & 0o100, f"tools/{name}: Permission denied")


class WhileKeyed(Base):
    def test_06_the_player_unkeys_when_the_cutoff_has_started_to_cut(self):
        radio = self.new_radio()
        p = self.keyed_player(radio, cut=self.cut_script(FAILS))
        p.send_signal(signal.SIGSTOP)
        time.sleep(0.6)
        p.send_signal(signal.SIGCONT)
        self.until(lambda: "THE CUT COMMAND FAILED" in self.errors(), 5, "the cutoff did not act")
        time.sleep(1)
        self.assertFalse(radio.keyed, "the cutoff says SWITCH OFF ITS POWER, and the player goes on playing")

    def test_07_a_terminal_that_is_almost_full_does_not_stop_the_cutoff(self):
        """A dropped SSH link: nobody reads the terminal. It says that it takes more, but not a whole line. cut() calls
        report_cut() before its first try. How full a terminal gets varies, so this tries ten of them."""
        line = f"rb cutoff: {tx.utc()} cutting: resetting the FPGA\n".encode()

        def terminal(lines):
            """A terminal that nobody reads, with this many lines in it, or as many as it takes."""
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            os.set_blocking(slave, False)
            done = 0
            while done < lines and select.select([], [slave], [], 0)[1] and os.write(slave, line) == len(line):
                done += 1
            os.set_blocking(slave, True)
            return slave, done
        tries = [subprocess.Popen([sys.executable, "-c", "import rb_tx_load as t; t.report_cut('cutting: resetting the FPGA')"],
                                  cwd=HERE, stderr=terminal(terminal(10**6)[1])[0]) for _ in range(10)]
        self.addCleanup(lambda: [(p.kill(), p.wait()) for p in tries])
        time.sleep(4)
        self.assertEqual([p.poll() for p in tries], [0] * 10, "None: still waiting for the terminal, so it never cuts")

    def test_08_a_cut_command_that_cannot_even_start_is_told(self):
        """A hung SD card: the system call that starts the program does not return."""
        radio = self.new_radio()
        p = self.keyed_player(radio, patch="subprocess.Popen = lambda *a, **k: time.sleep(1000)")
        p.kill()
        time.sleep(4)
        self.assertIn("MAY STILL BE KEYED", self.errors(), "4 s after the kill nobody has been told to switch off")


class SaysTooMuch(Base):
    def test_09_samples_that_had_stopped_before_the_cut_prove_nothing(self):
        radio = self.new_radio()
        p = self.keyed_player(radio)
        radio.deaf_after, radio.silent = 0, True        # the radio program hangs. The cut command returns 0, no more
        self.assertEqual(p.wait(20), 5)
        self.assertTrue(radio.keyed)
        self.assertNotEqual(self.log()["samples_after_cut"], "stopped", "they stopped before the cut; the terminal says: "
                            + self.errors().splitlines()[-1])

    def test_10_a_radio_held_by_a_failing_cutoff_is_not_just_in_use(self):
        radio = self.new_radio()
        p = self.keyed_player(radio, cut=self.cut_script(FAILS))
        p.kill()
        self.until(lambda: "THE CUT COMMAND FAILED" in self.errors(), 5, "the cutoff did not act")
        first = self.err
        q = subprocess.run([sys.executable, os.path.join(HERE, "rb_play.py"),
                            *review.st.command(radio, self.dir, self.iq(0.3))[2:]], capture_output=True, text=True, timeout=20)
        self.assertEqual(q.returncode, 2)
        self.assertTrue(os.path.exists(first))
        self.assertTrue(re.search("cutoff|keyed", q.stderr), "in a new terminal the operator reads only: " + q.stderr)

    def test_11_an_end_that_is_not_confirmed_is_told_on_the_terminal(self):
        radio = self.new_radio(deaf_after=100)  # it goes on sending samples but takes no more packets: stays keyed
        p = self.start_tool(radio, self.iq(0.5))
        code = p.wait(20)
        self.assertTrue(radio.keyed)
        self.assertTrue(code or "confirm" in self.errors(), "keyed, exit code 0, and not a word on the terminal")


if __name__ == "__main__":
    unittest.main()
