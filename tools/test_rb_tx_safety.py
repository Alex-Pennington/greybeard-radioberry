"""Tests of the transmit safety of rb_play.py and rb_tx_load.py, added after the review in docs/reviews/.

Everything runs against a simulated radio. It stays keyed until told otherwise, as the real one does.
To run the classes side by side:
for c in $(grep -oP '^class \\K\\w+' tools/test_rb_tx_safety.py); do python3 tools/test_rb_tx_safety.py $c & done; wait
"""
import fcntl
import json
import os
import select
import signal
import subprocess
import sys
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_play  # noqa: E402
import rb_rx  # noqa: E402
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

    def wait_keyed(self, radio, packets=120):
        self.until(lambda: radio.heard_keyed >= packets, 15, "never keyed")

    def kill_later(self, pid):
        self.addCleanup(lambda: os.path.exists(f"/proc/{pid}") and os.kill(pid, signal.SIGKILL))

    def until(self, test, seconds, why, errors=None):
        end = time.monotonic() + seconds
        while not test():
            if time.monotonic() > end:
                self.fail(f"{why}. The program said: {(errors or self.errors)()}")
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
                             ("fired", True, "had stopped before the cut", 5))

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


    def test_a_start_that_hangs_is_told_and_does_not_end_the_tries(self):
        """As with a hung SD card, the system call that starts the command does not return: this test holds a lease on
        the file, so the kernel lets nobody open it."""
        p = self.keyed("touch {cut}\n")
        old = signal.signal(signal.SIGIO, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGIO, old)
        with open(os.path.join(self.dir, "cut.sh"), "r+") as f:
            fcntl.fcntl(f, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            p.kill()
            self.until(lambda: self.errors().count("MAY STILL BE KEYED") > 1, 7, "nobody was told")
            self.assertFalse(os.path.exists(self.cut))
        self.until(lambda: os.path.exists(self.cut), 3, "it did not go on")


class CutFailsTxLoad(CutFails):
    tool = "rb_tx_load"


class CutAlone(Base):
    """cut() by itself, without a player."""

    def cut_alone(self, command, patch="", stderr=None):
        c = f"import os, sys, time; sys.path.insert(0, {HERE!r}); import rb_tx_load as t; t.CUT_TRY = t.CUT_PAUSE = 0.05\n{patch}\n"
        c += f"t.cut(os.open('/dev/null', 0), {command!r}, 'test{os.getpid()}', {self.dir + '/log'!r})"
        self.addCleanup(lambda: os.path.exists(tx.cut_mark(f"test{os.getpid()}")) and os.unlink(tx.cut_mark(f"test{os.getpid()}")))
        p = subprocess.Popen([sys.executable, "-c", c], stderr=stderr or subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_hanging_commands_that_cannot_be_killed_do_not_pile_up(self):
        script = self.cut_script("echo x >> {n}\nwhile [ ! -e {n}.go ]; do sleep 0.05; done\ntouch {cut}\n")
        p = self.cut_alone(script, "def kill(self): raise PermissionError\nt.subprocess.Popen.kill = kill")
        time.sleep(3)
        self.assertEqual(self.tries(), tx.CUT_AT_ONCE)
        with open(self.dir + "/log") as f:
            self.assertIn("5 tries hang", f.read())
        with open(self.n + ".go", "w"):
            pass
        self.assertEqual(p.wait(5), tx.CUT_DONE)                # one that ends after all still counts

    def test_the_first_try_comes_before_any_report_and_reports_cannot_stop_it(self):
        for fault in ("def report_cut(*a): raise MemoryError\nt.report_cut = report_cut",
                      "def report_cut(*a): time.sleep(1000)\nt.report_cut = report_cut",
                      "def tell(*a): raise SystemExit\nt.tell = tell"):
            with self.subTest(fault):
                p = self.cut_alone(f"touch {self.cut}", fault)
                self.assert_cut_within(3, "no try")
                os.unlink(self.cut)
                p.kill()

    def test_a_start_that_hangs_freezes_nothing(self):
        """Debian's Python 3.11.2 with vfork() stops here for as long as the start hangs, with the player's pipe open."""
        script = self.cut_script("touch {cut}\n")
        old = signal.signal(signal.SIGIO, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGIO, old)
        r, w = os.pipe()
        self.addCleanup(os.close, w)
        with open(script, "r+") as f:
            fcntl.fcntl(f, fcntl.F_SETLEASE, fcntl.F_WRLCK)
            c = f"import sys; sys.path.insert(0, {HERE!r}); import rb_tx_load as t; t.CUT_TRY = t.CUT_PAUSE = 0.05\n"
            c += f"print(flush=True); t.cut({r}, {script!r}, 'test{os.getpid()}', {self.dir + '/log'!r})"
            mark = tx.cut_mark(f"test{os.getpid()}")
            self.addCleanup(lambda: os.path.exists(mark) and os.unlink(mark))
            p = subprocess.Popen([sys.executable, "-c", c], pass_fds=[r], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            self.addCleanup(lambda: (p.kill(), p.communicate()))
            os.close(r)
            p.stdout.readline()

            def closed():
                try:
                    os.write(w, b"k")
                except BrokenPipeError:
                    return True
            def open_log():
                if not os.path.exists(self.dir + "/log"):       # the pipe closes before the first report
                    return ""
                with open(self.dir + "/log") as f:
                    return f.read()
            self.until(closed, 1, "the player's pipe is still open", str)
            self.until(lambda: open_log().count("FAILED") > 2, 2, "no second try", str)
            self.assertFalse(os.path.exists(self.cut))
        self.assertEqual(p.wait(5), tx.CUT_DONE)

    def test_a_child_stuck_before_the_command_does_not_hold_the_players_pipe(self):
        """The forked child has a copy of every open file until just before the command starts. If it is stuck before that,
        a copy of the pipe would let the player's beats succeed, and the player would stay keyed."""
        r, w = os.pipe()
        self.addCleanup(os.close, w)
        code = f"""
import sys, time
sys.path.insert(0, {HERE!r})
import rb_tx_load as t
t.cut_mark = lambda port: {self.dir + '/mark'!r}
t.real_fork = lambda: time.sleep(4)
Try = t.Try
def slow(command):              # the child is there before the cutoff goes on
    one = Try(command)
    time.sleep(0.2)
    return one
t.Try = slow
print(flush=True)
t.cut({r}, "true", "test", None)"""
        p = subprocess.Popen([sys.executable, "-c", code], pass_fds=[r], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.communicate()))
        os.close(r)
        p.stdout.readline()

        def closed():
            try:
                os.write(w, b"k")
            except BrokenPipeError:
                return True
        self.until(closed, 2, "the player's beats still succeed", str)

    def test_a_real_fork_starts_the_command_quickly(self):
        """With locked memory and real-time priority, where allowed. The figures are for docs/RB_PLAY.md."""
        code = f"""
import json, sys, time
sys.path.insert(0, {HERE!r})
import rb_tx_load as t
report = {{"real_time": t.real_time(t.CUTOFF_PRIORITY) or "yes", "locked": t.lock_memory() or "yes"}}
popen = t.subprocess.Popen
for kind in ("fork", "as Python likes"):
    if kind != "fork":
        t.subprocess.Popen = lambda *a, preexec_fn, **k: popen(*a, **k)
    ms = []
    for _ in range(50):
        start = time.monotonic()
        one = t.Try("true")
        while one.code() is None:
            time.sleep(0.0002)
        assert one.code() == 0, one.code()
        ms.append(round((time.monotonic() - start) * 1000, 1))
    report[kind + ", ms to the end of the command: median, worst"] = sorted(ms)[25], max(ms)
    worst = max(ms) if kind == "fork" else worst
print(json.dumps(report))
sys.exit(worst > 500)"""
        p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        print("start of the cut command:", p.stdout.strip(), file=sys.stderr)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_no_thread_to_be_had(self):
        p = self.cut_alone(f"touch {self.cut}", "def start(self): raise RuntimeError\nt.threading.Thread.start = start")
        self.assertEqual(p.wait(5), tx.CUT_DONE)
        self.assertTrue(os.path.exists(self.cut))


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
        self.assertRegex(self.errors(), r"cleared the mark of the cut on \d{4}-\d\d-\d\d")

    def test_the_mark_of_a_cutoff_that_is_still_trying_is_not_cleared(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(10), cut=self.cut_script("exit 1\n"))
        self.wait_keyed(radio)
        p.kill()
        self.until(lambda: os.path.exists(tx.cut_mark(radio.port)), 3, "no mark")
        for tool, args in (("rb_play", [self.iq(0.3, name="y.iq")]), ("rb_tx_load", ["--key", "0.3"])):
            with self.subTest(tool):
                self.assertEqual(self.start_tool(radio, "--restarted-after-cut", *args, tool=tool).wait(20), 2)
                self.assertIn("in use", self.errors())
                self.assertNotIn("has cleared", self.errors())

    def test_rb_tx_load_does_not_key_when_the_samples_never_change(self):
        radio = self.new_radio(amplitude=0.0)
        self.assertEqual(self.start_tool(radio, "--key", "0.3", tool="rb_tx_load").wait(20), 2)
        self.assertIn("never change", self.errors())
        self.assertEqual(radio.heard_keyed, 0)


class KeyRadio(review.Radio):
    """Shows its key state in its packets. Unproven whether the real radio does."""

    def packet(self, seq):
        p = bytearray(super().packet(seq))
        p[11] = p[523] = int(self.keyed)
        return bytes(p)


class UnkeyConfirmed(Base):
    """Finding 2."""

    def play(self, **kw):
        radio = KeyRadio(**kw)
        self.addCleanup(lambda: (setattr(radio, "quit", True), radio.join()))
        return self.start_tool(radio, self.iq(0.5)).wait(20)

    def test_confirmed_by_a_radio_that_shows_its_key(self):
        self.assertEqual(self.play(), 0, self.errors())
        self.assertIs(self.log()["unkey_confirmed"], True)

    def test_a_radio_that_still_shows_its_key_is_cut(self):
        self.assertEqual(self.play(deaf_after=100), 5)
        self.assertTrue(os.path.exists(self.cut))
        self.assertEqual((self.log()["unkey_confirmed"], self.log()["cutoff"]), (False, "fired"))

    def test_not_confirmed_by_a_radio_that_does_not_show_it(self):
        radio = self.new_radio()
        self.assertEqual(self.start_tool(radio, self.iq(0.3)).wait(20), 0)
        self.assertIs(self.log()["unkey_confirmed"], False)
        self.assertIn("did not show its key while keyed", self.log()["unkey_reason"])
        self.assertEqual(self.start_tool(radio, "--key", "0.3", tool="rb_tx_load").wait(20), 0, self.errors())
        with open(os.path.join(self.dir, "t.iq.json")) as f:
            self.assertIs(json.load(f)["unkey_confirmed"], False)


class Before(Base):
    """Findings 7, 8, 9 and 14: what is checked before key-up."""

    def test_no_other_tool_while_the_player_plays(self):
        radio = self.new_radio()
        player = self.start_tool(radio, self.iq(4))
        self.wait_keyed(radio)
        other = os.path.join(self.dir, "other.iq")
        for c in (["rb_rx.py", "--freq", "10000000"], ["rb_tx_load.py", "--dummy-load-confirmed", "--tx-freq", "10000000",
                                                       "--rx-freq", "9999000", "--cut-command", "true"]):
            with self.subTest(c[0]):
                p = subprocess.run([sys.executable, os.path.join(HERE, c[0]), *c[1:], "--port", str(radio.port),
                                    "--out", other], capture_output=True, text=True, timeout=20)
                self.assertEqual(p.returncode, 2)
                self.assertIn("the radio is in use", p.stderr)
        self.assertEqual(player.wait(20), 0, self.errors())

    def test_player_refused_while_another_tool_receives(self):
        radio = self.new_radio()
        p = subprocess.Popen([sys.executable, os.path.join(HERE, "rb_rx.py"), "--freq", "10000000", "--port", str(radio.port),
                              "--seconds", "30", "--out", os.path.join(self.dir, "r")])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.until(lambda: radio.received, 10, "rb_rx did not start")
        self.assertEqual(self.start_tool(radio, self.iq(0.3)).wait(20), 2)
        self.assertIn("the radio is in use", self.errors())

    def test_an_empty_rest_file_is_not_a_rest(self):
        with open(os.path.join(self.dir, "rest"), "w"):
            pass
        radio = self.new_radio()
        self.assertEqual(self.start_tool(radio, self.iq(0.3)).wait(20), 2)
        self.assertIn("cannot read", self.errors())
        self.assertEqual(radio.heard_keyed, 0)

    def test_total_key_time(self):
        radio = self.new_radio()
        files = [self.iq(25, name=f"{i}.iq") for i in range(3)]
        for extra in (["--max-key-seconds", "60"], ["--max-total-seconds", "70"], ["--max-total-seconds", "3701"]):
            with self.subTest(extra):
                self.assertEqual(self.start_tool(radio, *files, *extra).wait(20), 2)
                self.assertIn("max-total-seconds", self.errors())
        self.assertEqual(radio.received, [])

    def test_missing_priority_and_memory_lock_are_told_before_key_up(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(3), patch="""
def no(*a): raise PermissionError(1, "Operation not permitted")
os.sched_setscheduler = no
rb_tx_load.lock_memory = lambda: "NO: test"
real = rb_tx_load.Cutoff.beat
def beat(self):
    rb_tx_load.say("first beat")
    rb_tx_load.Cutoff.beat = real
    real(self)
rb_tx_load.Cutoff.beat = beat""")
        self.assertEqual(p.wait(20), 0)
        before = self.errors().split("first beat")[0]
        self.assertIn("real_time_priority: NO: Operation not permitted", before)
        self.assertIn("memory_locked: NO: test", before)
        self.assertEqual((self.log()["real_time_priority"], self.log()["memory_locked"]),
                         ("NO: Operation not permitted", "NO: test"))

    def test_the_player_is_never_above_its_cutoff(self):
        """A system that allows priority 10 but not 20."""
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(3), patch="""
real = rb_tx_load.real_time
rb_tx_load.real_time = lambda n: "NO: test" if n > 10 else real(n)""")
        self.wait_keyed(radio)
        self.assertEqual(os.sched_getscheduler(p.pid), os.SCHED_OTHER)
        self.assertEqual(p.wait(20), 0)

    def test_a_priority_from_whoever_started_the_program_is_given_up(self):
        """As above, but the program already runs at real-time priority 10. It must not stay there without its cutoff."""
        for tool, args in (("rb_play", [self.iq(3)]), ("rb_tx_load", ["--key", "3"])):
            for flag in ("0", "os.SCHED_RESET_ON_FORK"):        # with the flag the cutoff does not inherit the priority
                with self.subTest(tool=tool, flag=flag):
                    radio = self.new_radio()
                    p = self.start_tool(radio, *args, tool=tool, patch=f"""
try:
    os.sched_setscheduler(0, os.SCHED_FIFO | {flag}, os.sched_param(10))
except OSError:
    sys.exit(77)
real = rb_tx_load.real_time
rb_tx_load.real_time = lambda n: "NO: test" if n > 10 else real(n)""")
                    self.until(lambda: radio.heard_keyed >= 120 or p.poll() == 77, 15, "never keyed")
                    if p.poll() == 77:
                        self.skipTest("this system does not allow real-time priority")
                    self.assertEqual(os.sched_getscheduler(p.pid) & ~os.SCHED_RESET_ON_FORK, os.SCHED_OTHER)
                    self.assertEqual(p.wait(20), 0, self.errors())
                    if tool == "rb_play":
                        os.unlink(os.path.join(self.dir, "rest"))

    def test_a_priority_that_is_not_real_time_is_no_error(self):
        """Linux may forbid the way from idle priority back to normal. That must not stop the program with an error."""
        code = ("import os, rb_tx_load as t; os.sched_setscheduler(0, os.SCHED_IDLE, os.sched_param(0)); t.normal_priority(); "
                "assert os.sched_getscheduler(0) == os.SCHED_IDLE")
        p = subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)

    def test_no_program_is_started_while_keyed(self):
        """Python can hold up the whole player while a program starts, so the player starts none. sudo is asked before."""
        for tool, args in (("rb_play", [self.iq(1)]), ("rb_tx_load", ["--key", "1"])):
            with self.subTest(tool):
                radio = self.new_radio()
                p = self.start_tool(radio, *args, tool=tool, patch="""
armed = False
def hook(event, _):
    if event in ("subprocess.Popen", "os.fork", "os.forkpty", "os.posix_spawn", "os.system", "os.exec"):
        os.write(2, f"{event} {'WHILE KEYED' if armed else 'before'}\\n".encode())
sys.addaudithook(hook)
real = rb_tx_load.Cutoff.beat
def beat(self):
    global armed
    armed = True
    real(self)
rb_tx_load.Cutoff.beat = beat""")
                self.assertEqual(p.wait(20), 0, self.errors())
                self.assertIn("os.fork before", self.errors())              # the cutoff: so the hook works
                self.assertNotIn("WHILE KEYED", self.errors())

    def test_the_cutoff_has_the_higher_priority(self):
        code = "import rb_tx_load as t; print(t.real_time(t.CUTOFF_PRIORITY), t.lock_memory())"
        if subprocess.run([sys.executable, "-c", code], cwd=HERE, capture_output=True, text=True).stdout != "None None\n":
            self.skipTest("this system does not allow it")
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(3))
        self.wait_keyed(radio)
        for pid, priority in ((p.pid, tx.PRIORITY), (self.cutoff_pid(p), tx.CUTOFF_PRIORITY)):
            self.assertEqual((os.sched_getscheduler(pid), os.sched_getparam(pid).sched_priority), (os.SCHED_FIFO, priority))
            with open(f"/proc/{pid}/status") as f:
                self.assertNotIn("VmLck:\t       0 kB", f.read())
        self.assertEqual(p.wait(20), 0)
        self.assertEqual((self.log()["real_time_priority"], self.log()["memory_locked"]), ("yes", "yes"))

    def test_only_the_thread_that_sends_has_real_time_priority(self):
        """The file reader calculates for 20 to 30 ms at a time. With the priority it holds up the radio program."""
        if subprocess.run([sys.executable, "-c", "import rb_tx_load as t; print(t.real_time(t.CUTOFF_PRIORITY))"],
                          cwd=HERE, capture_output=True, text=True).stdout != "None\n":
            self.skipTest("this system does not allow it")
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(9))      # long enough that the reader is still there
        self.wait_keyed(radio)
        policy = {int(t): os.sched_getscheduler(int(t)) for t in os.listdir(f"/proc/{p.pid}/task")}
        self.assertEqual(policy.pop(p.pid), os.SCHED_FIFO)
        self.assertTrue(policy)
        self.assertEqual(set(policy.values()), {os.SCHED_OTHER})
        self.assertEqual(p.wait(30), 0, self.errors())
        self.assertGreaterEqual(self.log()["fewest_blocks_ready"], 1)


class BothDead(Base):
    """Finding 4, in place of the review's test_04. systemd itself does not run here, only its cut command."""

    def unit(self):
        with open(os.path.join(HERE, "rb_play.service")) as f:
            lines = [x.strip().split("=", 1) for x in f if "=" in x and not x.startswith("#")]
        return dict(lines)

    def stop_post(self, result, pinctrl):
        """Run the unit's cut command as systemd would, with a stand-in for pinctrl."""
        with open(os.path.join(self.dir, "pinctrl"), "w") as f:
            f.write("#!/bin/sh\n" + pinctrl.format(n=self.n, cut=self.cut))
        os.chmod(f.name, 0o755)
        prefix, script = self.unit()["ExecStopPost"].split(" -c ")
        self.assertEqual(prefix, "+/bin/sh")
        mark = os.path.join(self.dir, "mark")
        script = script.strip("'").replace("$$", "$").replace(tx.cut_mark(1024), mark)
        p = subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=15,
                           env={"PATH": self.dir + ":" + os.environ["PATH"], "SERVICE_RESULT": result})
        return p.stdout, os.path.exists(mark)

    def test_the_unit_cuts_until_it_succeeds_and_marks_the_cut(self):
        for result in ("signal", "exit-code", "timeout", "oom-kill"):
            with self.subTest(result):
                self.assertEqual(self.stop_post(result, 'echo "$@" > {cut}\n'), ("the cut command succeeded\n", True))
                with open(self.cut) as f:
                    self.assertEqual(f.read().split(), tx.CUT.split()[3:])      # the same as the player's cutoff
        out, _ = self.stop_post("signal", FAIL_3)
        self.assertEqual((self.tries(), out.count("SWITCH OFF")), (4, 3))
        os.unlink(self.n)
        out, _ = self.stop_post("signal", "echo x >> {n}\n[ $(wc -l < {n}) -ge 2 ] || exec sleep 100\n")
        self.assertEqual((self.tries(), out.count("SWITCH OFF")), (2, 1))

    def test_the_unit_does_not_cut_after_a_clean_end(self):
        self.assertEqual(self.stop_post("success", "touch {cut}\n"), ("", False))
        self.assertFalse(os.path.exists(self.cut))

    def test_the_unit_file(self):
        u = self.unit()
        self.assertEqual((u["Restart"], u["LimitMEMLOCK"], int(u["LimitRTPRIO"])), ("no", "infinity", tx.CUTOFF_PRIORITY))
        self.assertGreater(int(u["RuntimeMaxSec"]), 0)
        self.assertNotIn("WantedBy", u)                                     # it cannot start by itself
        self.assertNotIn("confirmed", u["ExecStart"])                       # the operator confirms each run
        # Both seen with a real systemd: without the "-" ExecStopPost= never runs, because the file is gone by then, and
        # without SendSIGKILL=no the retries end after TimeoutStopSec.
        self.assertEqual((u["EnvironmentFile"], u["SendSIGKILL"]), ("-/run/rb_play.env", "no"))
        self.assertLessEqual(int(u["TimeoutStopSec"]), 3)                   # systemd may wait this long before it cuts

    def test_the_units_cut_goes_on_after_sigterm(self):
        """systemd sends it when TimeoutStopSec is over."""
        with open(os.path.join(self.dir, "pinctrl"), "w") as f:
            f.write("#!/bin/sh\n" + FAIL_3.format(n=self.n, cut=self.cut))
        os.chmod(f.name, 0o755)
        script = self.unit()["ExecStopPost"].split(" -c ")[1].strip("'").replace("$$", "$")
        p = subprocess.Popen(["/bin/sh", "-c", script.replace(tx.cut_mark(1024), os.path.join(self.dir, "mark"))],
                             env={"PATH": self.dir + ":" + os.environ["PATH"], "SERVICE_RESULT": "signal"},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.until(lambda: os.path.exists(self.n), 3, "no try", str)
        p.terminate()
        self.assertEqual(p.wait(10), 0)
        self.assertTrue(os.path.exists(self.cut))

    def test_more_than_60_s_needs_no_option(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(65, name="a.iq"))
        self.wait_keyed(radio)
        p.terminate()
        self.assertEqual(p.wait(10), 1)


class Refusals(Base):
    """Findings 13, 15, 16 and 17."""

    def test_another_cut_command_is_told_and_logged(self):
        radio = self.new_radio()
        for tool, args, log in (("rb_play", [self.iq(0.3)], self.log),
                                ("rb_tx_load", ["--key", "0.3"], lambda: self.read("t.iq.json"))):
            with self.subTest(tool):
                self.assertEqual(self.start_tool(radio, *args, cut="true", tool=tool).wait(20), 0)
                self.assertIn("WARNING: the cutoff will run 'true'", self.errors())
                self.assertEqual(log()["cut_command"], "true")

    def read(self, name):
        with open(os.path.join(self.dir, name)) as f:
            return json.load(f)

    def test_the_cutoffs_limit_is_within_max_key_seconds(self):
        self.assertAlmostEqual(rb_play.limits(3600)[1], 3606.6)
        radio = self.new_radio()
        for name in ("57.iq", "1.iq"):
            extra = ["--max-key-seconds", "60" if name == "57.iq" else "4"]
            self.assertEqual(self.start_tool(radio, self.iq(float(name[:-3]), name=name), *extra).wait(20), 2)
            self.assertIn("could stay keyed", self.errors())
        self.assertEqual(radio.received, [])

    def test_no_shortened_options(self):
        radio = self.new_radio()
        full = "--dummy-load-confirmed"
        c = [w.replace(full, "--dum") for w in review.st.command(radio, self.dir, self.iq(0.3))]
        load = [sys.executable, os.path.join(HERE, "rb_tx_load.py"), "--dum", "--tx-freq", "10000000", "--rx-freq", "9999000",
                "--out", os.path.join(self.dir, "t"), "--port", str(radio.port), "--cut-command", "true"]
        for args in (c, load):
            p = subprocess.run(args, capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 2)
            self.assertIn("--dum", p.stderr)
        self.assertEqual(radio.received, [])

    def test_damaged_files_are_refused_without_a_traceback(self):
        x, w = self.iq(0.1), os.path.join(self.dir, "a.wav")
        with open(x + ".json", "w") as f:
            f.write("[" * 200000)
        with open(w, "wb") as f:            # the first chunk is longer than the file
            f.write(b"RIFF\x24\0\0\0WAVEjunk\xf0\xff\xff\xff" + bytes(20))
        for path in (x, w):
            with self.subTest(path), self.assertRaises(rb_play.FileRefused):
                rb_play.Source(path)


class Gaps(Base):
    """Finding 10."""

    def gap(self, p):
        p.send_signal(signal.SIGSTOP)
        time.sleep(0.15)
        p.send_signal(signal.SIGCONT)
        time.sleep(0.4)

    def test_stops_after_too_many_underruns(self):
        for extra, gaps in ((["--max-underruns", "0"], 1), ([], 4)):
            with self.subTest(gaps):
                radio = self.new_radio()
                p = self.start_tool(radio, self.iq(20, name=f"{gaps}.iq"), *extra)
                self.wait_keyed(radio)
                for _ in range(gaps):
                    self.gap(p)
                self.assertEqual(p.wait(5), 6)
                self.assertIn(f"stopped after {gaps} underrun", self.log()["result"])
                self.assertFalse(radio.keyed or os.path.exists(self.cut))
                os.unlink(os.path.join(self.dir, "rest"))

    def test_a_full_terminal_does_not_hold_up_the_packets(self):
        radio = self.new_radio()
        r, w = os.pipe()
        self.addCleanup(lambda: (os.close(r), os.close(w)))
        args = review.st.command(radio, self.dir, "--cut-command", f"touch {self.cut}", self.iq(3))
        p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=w)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        self.until(lambda: radio.heard_keyed > 120, 15, "never keyed", lambda: os.read(r, 9999))
        while select.select([], [w], [], 0)[1]:         # now fill it; the write end can block, as a terminal does
            os.write(w, bytes(4096))
        self.gap(p)
        self.until(lambda: not radio.keyed, 6, "still keyed", str)
        self.assertFalse(os.path.exists(self.cut))
        self.assertEqual(radio.fpga.underruns, 1)


class Features(Base):
    """Finding 18: one test for each safety feature that could be removed without any test noticing."""

    def free(self, radio):
        """True once no process holds the radio."""
        with open("/proc/net/unix") as f:
            return f"@rb_play.{radio.port}\n" not in f.read()

    def ends(self, code, says, *args, radio=None, **kw):
        radio = radio or self.new_radio()
        self.assertEqual(self.start_tool(radio, *(args or [self.iq(0.3)]), **kw).wait(20), code, self.errors())
        self.assertIn(says, self.errors())
        return radio

    def custom_radio(self, packet):
        """A radio whose packets are made by packet(radio, real, seq)."""
        class Custom(review.Radio):
            def packet(self, seq):
                return packet(self, super().packet, seq)
        r = Custom()
        self.addCleanup(lambda: (setattr(r, "quit", True), r.join()))
        return r

    def test_01_every_keyed_packet_is_checked(self):
        for what, head in (("PA, tuner or filter bits", "SYNC + bytes([0x13, 0, 8, 0, 0])"),
                           ("register 0x1e", "SYNC + bytes([0x1f, 0, 0, 0, 0])")):
            with self.subTest(what):
                radio = self.ends(4, what, patch=f"""
from rb_rx import SYNC
real = tool.Player.quiet
def quiet(self):
    real(self)
    self.heads = [{head}] * len(self.heads)
tool.Player.quiet = quiet""")
                self.assertEqual(radio.heard_keyed, 0)

    def test_02_file_changed_since_the_check(self):
        radio = self.ends(2, "changed since it was checked", patch="""
real = tool.Source.set_level
def set_level(self, level):
    real(self, level)
    with open(self.path, "r+b") as f: f.write(bytes(1000))      # quieter, and the same size
    os.utime(self.path, (1, 1))
tool.Source.set_level = set_level""")
        self.assertEqual(radio.heard_keyed, 0)

    def test_03_unkeyed_session_incomplete(self):
        radio = self.ends(2, "did not complete", patch="""
real = rb_rx.Receiver.record
rb_rx.Receiver.record = lambda self, out, seconds: real(self, out, 0.1)""")
        self.assertEqual(radio.heard_keyed, 0)

    def test_04_key_input_active_just_before_key_up(self):
        def packet(radio, real, seq):
            p = bytearray(real(seq))
            if list(radio.received).count(rb_rx.START) > 1:         # not yet in the first, unkeyed session
                p[11] = 1
            return bytes(p)
        radio = self.ends(3, "key or PTT input active", radio=self.custom_radio(packet))
        self.assertEqual(radio.heard_keyed, 0)

    def test_05_rest_is_booked_before_key_up(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(20), "--duty", "0.5")
        self.wait_keyed(radio)
        p.kill()
        self.assert_cut_within(2, "not cut")
        self.until(lambda: self.free(radio), 2, "the cutoff did not end")
        rest = rb_play.Rest(os.path.join(self.dir, "rest"), 0.5)
        self.addCleanup(rest.f.close)
        self.assertGreater(rest.seconds_left(), 35)                 # what is left of 20 s of key time, and 20 s of rest

    def test_06_paused_cutoff_is_noticed(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(10))
        self.wait_keyed(radio)
        self.kill_later(self.cutoff_pid(p))
        os.kill(self.cutoff_pid(p), signal.SIGSTOP)
        self.until(lambda: not radio.keyed, 2, "played on without a cutoff")
        self.assertEqual(p.wait(10), 2)
        self.assertIn("gone or stopped", self.errors())

    def test_07_no_permission_for_the_cut_command(self):
        with open(os.path.join(self.dir, "sudo"), "w") as f:
            f.write("#!/bin/sh\nexit 1\n")
        os.chmod(f.name, 0o755)
        radio = self.ends(2, "no permission to run the cutoff command", cut="sudo -n true",
                          patch=f"os.environ['PATH'] = {self.dir!r} + ':' + os.environ['PATH']")
        self.assertEqual(radio.received, [])

    def test_07_a_cut_command_that_cannot_be_read(self):
        for tool, args in (("rb_play", [self.iq(0.3)]), ("rb_tx_load", ["--key", "0.3"])):
            with self.subTest(tool):
                radio = self.ends(2, "cannot read the cutoff command", *args, cut='"', tool=tool)
                self.assertNotIn("Traceback", self.errors())
                self.assertEqual(radio.received, [])

    def test_07_the_cutoff_has_a_name_of_its_own(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(10))
        self.wait_keyed(radio)
        for name in ("comm", "cmdline"):
            with open(f"/proc/{self.cutoff_pid(p)}/{name}") as f:
                self.assertEqual(f.read().strip("\0\n"), "rb_cutoff")

    def test_08_wrong_sample_rate(self):
        radio = self.ends(2, "samples per second, not 48000", radio=self.new_radio(rate=96000))
        self.assertEqual(radio.heard_keyed, 0)

    def test_09_many_packets_lost_at_once(self):
        def packet(radio, real, seq):
            return real(seq + (200 if radio.heard_keyed > 150 else 0))
        self.ends(2, "packets lost at once", self.iq(5), radio=self.custom_radio(packet))

    def test_10_file_reader_stalls_while_keyed(self):
        radio = self.new_radio()
        p = self.start_tool(radio, self.iq(8), patch="""
real = tool.Source.payloads
def stuck(self):
    for i, b in enumerate(real(self)):
        if i == 7: time.sleep(60)
        yield b
tool.Source.payloads = stuck""")
        self.wait_keyed(radio)
        self.until(lambda: not radio.keyed, 7, "stayed keyed with nothing to send")
        self.assertEqual(p.wait(15), 2)
        self.assertIn("the file reader stalled", self.errors())

    def test_11_cutoff_ignores_the_signals_that_end_the_player(self):
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            with self.subTest(s):
                radio = self.new_radio()
                p = self.start_tool(radio, self.iq(10))
                self.wait_keyed(radio)
                pid = self.cutoff_pid(p)
                os.kill(pid, s)
                time.sleep(0.05)
                p.kill()
                self.assert_cut_within(1.5, "the signal ended the cutoff")
                os.unlink(self.cut)
                os.unlink(os.path.join(self.dir, "rest"))

    def test_12_frequency_limits(self):
        for f in ("30000001", "1799999"):
            with self.subTest(f):
                radio = self.ends(2, "1.8 to 30 MHz", self.iq(0.3), "--tx-freq", f)
                self.assertEqual(radio.received, [])


if __name__ == "__main__":
    unittest.main()
