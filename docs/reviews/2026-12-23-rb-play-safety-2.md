# Second safety review of tools/rb_play.py, 2026-12-23

Reviewed: pull request #19, branch `claude/radioberry-tx-safety-fixes-uquih3` at `95ca3eb`. Nothing was fixed here.
The [first review](2026-12-23-rb-play-safety.md) found 18 faults; this one checks the fixes and looks for new faults.

**Afterwards the 14 findings were fixed**, and the retries under systemd; see [RB_PLAY.md](../RB_PLAY.md). The text below is about the
programs as they were. Testing the unit with a real systemd then showed a fault that this review missed: its own cut
command never ran, because the options file that it had to read again was already deleted. That is fixed too.

The use it is judged for: a Raspberry Pi 4 with a Radioberry on a dummy load, no amplifier, someone at the power switch, at
most 60 s keyed per command.

**Everything ran against a simulated radio on a 4-core x86-64 cloud computer.** No Radioberry, no Raspberry Pi, no real
`pinctrl`. `sudo` was the real one where it says so. "Read" means found by reading only. "Unproven" means nobody has
shown it.

## Verdict

The player itself is sound: 2503 runs with injected exceptions, and none ended keyed without a cut or keyed with exit code 0.
**What is not ready is the proof that the cutoff works.** The player's check and step 1 of the manual can both pass with a cutoff
that can never run (finding 1), and step 1 does not show its result (finding 3). Fix findings 1 to 3 before the first key-up. Two
of them are changes to the manual only.

## Findings, ranked

Each test is in `tools/test_rb_play_review2.py`; the number in its name is the finding.
Run one with `python3 tools/test_rb_play_review2.py -k test_01`.

### Must fix before the first key-up into a dummy load

| # | Fault and how it hurts | Where | Smallest fix |
|---|---|---|---|
| 1 | **A password typed a moment ago makes a useless cutoff look good.** `sudo` remembers a password for one terminal session. The cutoff runs in a session of its own (`os.setsid()`), where it does not count. If this user needs a password, and the operator has just used `sudo` to start the driver, then step 1 by hand works, the player's check passes, and it keys. After `kill -9` the cutoff got "a password is required" on every try, for good. Seen with the real `sudo` 1.9.15 and a stand-in for `pinctrl`. It does not happen where `sudo` never asks this user for a password; whether that is so on this Pi is unproven | `rb_play.py:570`, `rb_tx_load.py:228`, `RB_PLAY.md:253` | Add `start_new_session=True` to the check at line 570. In step 1, run `sudo -K` first, so that `sudo -n pinctrl ...` works only if it needs no password. **The step is needed too:** if any other command is allowed without a password, `sudo -n -l` says yes for `pinctrl` as well (seen) |
| 2 | **Step 4 says "`kill -9`" and not of what.** The cutoff has the same command line as the player. The usual `pkill -9 -f rb_play.py` or `killall -9 python3` kills both, and the radio stays keyed until someone switches it off, past 60 s | `RB_PLAY.md:261`, `rb_tx_load.py:224` | Give the command: `pkill -9 -o -f 'python3 .*rb_play.py'` (`-o`: only the oldest, which is the player), and the same with `-STOP`. Warn against the others. For the test to pass, the cutoff also needs a command line of its own |
| 3 | **Step 1 cannot be judged.** "The samples must stop or turn constant", but `rb_rx.py` prints nothing while it runs. With samples that turn constant half way it ends with `"result": "ok"` and exit code 0, the same as if the cut had done nothing. The operator then keys without knowing whether the cutoff can cut | `RB_PLAY.md:253`, `rb_rx.py:178, 261-272` | Print in `rb_rx.py` whether the last samples were constant, and say in step 1 what to look for |

### Must fix before an unattended hour

| # | Fault | Where | Smallest fix |
|---|---|---|---|
| 4 | `rb_tx_load.py` does not check the cut command. With `/no/such/command` it keys and ends with exit code 0. In the manual it comes after the player, which has checked the same default command | `rb_tx_load.py:481-484` | Use the player's check in both |
| 6 | **The player goes on playing while the cutoff says "SWITCH OFF ITS POWER".** After a pause of 0.6 s with a cut command that fails, the player resumes. Its beats still go into the pipe, which nobody reads any more, so it stays keyed to the planned end | `rb_tx_load.py:141-186` | Close the pipe at the start of `cut()`: the next beat fails and the player unkeys |
| 7 | **The cutoff reports before it cuts.** `say()` asks whether the terminal takes something, not whether it takes a whole line. On a terminal that nobody reads any more, such as a dropped SSH link, and that is nearly full (about 20 kB), the write never returns and no cut is tried. It was so in 2 of 3 full runs, and for 7 or 8 of 10 terminals. It also ends the endless retry: about 115 lines of failed tries fill a terminal, which takes about a minute. For the same reason, an exception in the reporting ends the cutoff before its first try | `rb_tx_load.py:90-96, 144, 167` | Write to the terminal in a thread, as is done for the log file. Make the first try before any report |
| 8 | **A cut command that cannot start is not told.** The 2 s limit begins after `Popen()` returns. If a hung SD card holds up the start of `sudo`, the cutoff waits there: no second try and no warning. If the player was killed, nobody says anything. Tested with a stand-in for `Popen` that does not return | `rb_tx_load.py:150-152` | A timer thread that warns after 3 s |
| 9 | **"samples from the radio: stopped" when they had stopped before the cut.** That is the usual case when the radio program hangs. They prove nothing then, but the warning is left out. If the command returned 0 without effect, the radio is keyed | `rb_tx_load.py:393-417` | Say "had stopped before the cut", and keep the warning |
| 11 | **Keyed, with exit code 0, and not a word on the terminal**, when the radio program sends samples but takes no packets. This is finding 2 of the first review. The log has `unkey_confirmed: false` and the manual explains it | `rb_play.py:657-660` | Print one line when unkeying is not confirmed |

### Can wait

| # | Fault | Where | Smallest fix |
|---|---|---|---|
| 5 | `tools/rb_play.py` and `tools/rb_play_selftest.py` cannot be run as the manual writes them: "Permission denied" | File modes | `git update-index --chmod=+x` for both |
| 10 | While a cutoff is still trying, a new command says only "another rb_play is running". In a new terminal nothing tells the operator that the radio may be keyed | `rb_rx.py:67` | Mention the cutoff in the message |
| 12 | The rest of the first steps cannot be followed word by word: see below | `RB_PLAY.md:244-271` | See below |
| 13 | `--restarted-after-cut` left in a repeated command line silently clears the next mark too (read). An FPGA still held in reset is caught: its samples never change | `rb_tx_load.py:110-116` | Print that a mark was cleared, with its date |
| 14 | `--cut-command '"'` ends in a traceback, before key-up | `rb_play.py:566` | Catch `ValueError` |

On a scratch copy, small fixes for all but 2 made the tests of 1 and 3 to 11 pass (10 of 11). Of the author's tests, five
classes were run on that copy. `Cut`, `Paths`, `Play` and `Refuse` passed. In `CutFails`, two tests failed, because they
expect the word `stopped` that fix 9 changes.

## 1. What the fixes brought in

| Looked at | Result |
|---|---|
| Fork and signals | Signals are blocked over the fork, and ignored in the cutoff. Nothing found |
| Endless retry | Works for commands that fail or hang. Faults: 1, 6, 7, 8 |
| Real-time priority | **No starvation seen.** Every loop waits or sleeps, except that unkeying can run without a pause for 0.5 s when the radio program is gone (read). A 5 ms ticker at normal priority was at most 2.5 ms late beside the player on 4 cores, and 1.4 ms on one shared core; beside a failing cutoff 1.2 and 1.6 ms. Single runs of 5 s; the Pi is slower and unproven |
| Locked memory | Used only without a limit, so it cannot make a request for memory fail. Only pages already used are locked, so the first cut may still read from the card (the manual says so) |
| Lock held by the cutoff | Right: nothing else can use a radio that may be keyed. Only the message is poor (10) |
| Mark in `/dev/shm` | Holds for both programs and is gone after a restart. Nothing found but 13 |

## 2. From key-up to the end

An exception was raised at each line that runs after key-up, at its first and, where there is one, its 40th pass, in the player
and in the cutoff process:

| Program | Radio | Kinds | Runs | Keyed without a cut | Keyed with exit code 0 |
|---|---|---|---|---|---|
| `rb_play.py` | Normal | `OSError`, `RuntimeError`, `KeyboardInterrupt` | 957 | 0 | 0 |
| `rb_tx_load.py` | Normal | The same | 810 | 0 | 0 |
| `rb_play.py` | Goes silent while keyed | `OSError`, `MemoryError` | 736 | 0 | 0 |

In 5 of the 957 runs the exception was not reached, mostly because the busy test computer failed the check of the sample rate before
key-up. In 52 of the 736 runs the exception ended the cutoff itself without a cut. The simulated radio still took the player's
unkeyed packets, and the player warned with exit code 5. With a dead player nobody would have acted (7).

Ways to end keyed that are left: 1, 2 and 11 above, both processes killed or paused, and a hung Pi. The last two are in
the manual.

## 3. The first steps, as an operator who does not know Python

Apart from 1, 2 and 3, the gaps below stop the operator or waste time. None was found to key the radio wrongly.

| Step | Gap | Needed |
|---|---|---|
| Prepare | "Run the tests": no command | `python3 -m unittest discover -s tools` (9 minutes on the test computer) |
| Prepare | "Start the driver and the radio program": no command. `run_ale.sh stop` has just stopped the radio program, and `run_ale.sh start` starts the scan too | `sudo systemctl start rb-driver rb-host`, where `run_ale.sh install` was used |
| Prepare | `rb_rx.py` without options is refused | `tools/rb_rx.py --freq 10000000 --seconds 60 --out rx.iq` |
| Prepare | Priority and memory limits are checked in the log of step 2, **after** the first key-up. The limits file names a user `radio`, who may not exist | Set them here, for the user who runs the player. Check with `ulimit -r` (20) and `ulimit -l` (unlimited) |
| 1 | "Time the command" | `time sudo -n pinctrl set 27 op dl` |
| 1, 4, 5 | "Restart the driver": no command, and the obvious one does nothing. `load_driver.sh` skips loading while `/dev/radioberry` exists (read), so the FPGA stays empty. PI4_FIRST_RECEIVE.md says to reboot instead of unloading | Restart the Pi. Then `run_ale.sh stop` **again**, because the scan starts at boot, then `sudo systemctl start rb-host` |
| 2 | No way to make the 5 s file with a 1000 Hz tone, or the 50 s file | A command or a small tool that writes them |
| 2 | "Starts at the expected level", but no level is given | A number, or "note the level" |
| 3 | `rb_tx_load.py` without options is refused. Its default `--amp 0.5` is 14 dB above the `--peak 0.1` of step 2 | `tools/rb_tx_load.py --dummy-load-confirmed --tx-freq 10000000 --rx-freq 9999000 --key 1 --amp 0.1 --out key.iq` |
| 4 | After `kill -STOP` the player stays there, stopped, and holds the lock | Nothing more if the Pi is restarted, as above |
| 5 | The user in the unit needs `sudo` for `pinctrl` without a password, but no line for it is given | A line for `/etc/sudoers.d/`: `radio ALL=(root) NOPASSWD: /usr/bin/pinctrl set 27 op dl` (path to be checked on the Pi) |

The order is right, but for the limits.

## 4. Mistakes with the options

26 command lines with ordinary mistakes were run: options missing, cut short or given twice as large, MHz for Hz, `10e6`, a comma for a
point, percent, `nan`, `inf`, negative values, files too long alone or together. **None keyed the radio.** Without
`--external-cutoff-confirmed`, no option allows more than 60 s for one command: 56.6 s of I/Q is accepted (59.9 s with the
cutoff's margin), 56.7 s is refused. A slow cut command comes on top of that. No option raises the power above `--peak`. Leaving out `--peak`
sends the file as it is, up to full scale; the manual says so.

## 5. The tests

| Run | Result |
|---|---|
| `python3 -m unittest discover -s tools`, as an ordinary user | 176 tests, all pass, 1 skipped (real-time priority, not allowed there); 515 s |
| `python3 tools/test_rb_tx_safety.py Before`, as root, with the skipped test | 7 tests, all pass |
| `python3 -m unittest discover -s tools/ale` | 3 tests, pass, 1 skipped (needs the ALE programs) |
| `python3 tools/test_rb_play_review2.py` | 11 tests, **all 11 fail**, as they should. Until the faults are fixed, `discover -s tools` fails too |

Python 3.13 and NumPy 2.5.3. The first review's tests, as they are in the author's tree, are among the 176. The removal of
safety features, one at a time, was not repeated.

## For an unattended hour, noted in passing (read)

- An external cutoff that does not run on the Pi is still the only full answer.
- A cut command that hangs, run by `sudo`, cannot be killed. A new one is added every 2.5 s without limit, about 1400 an hour.
- Under systemd the retry is not endless. After `TimeoutStopSec=15` systemd kills the cutoff, its own `ExecStopPost=` tries for
  at most 15 s more, and then nobody tries.

## What the operator must do first on the real hardware

After findings 1 to 3 are fixed, and **before any key-up**, as the user who will run the player:

1. Start `rb_rx.py`. In a second terminal: `sudo -K`, so that no password is remembered, then `time sudo -n pinctrl set 27 op dl`.
2. It must succeed, and the samples must stop or turn constant. If it says that a password is required, set up the `sudoers`
   line above and start again.
3. Restart the Pi, stop the scan, start the radio program, and only then go on with step 2 of the manual.
