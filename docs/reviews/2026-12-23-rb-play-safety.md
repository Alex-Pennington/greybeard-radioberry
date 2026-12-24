# Safety review of tools/rb_play.py, 2026-12-23

Reviewed: pull request #11, branch `claude/radioberry-iq-sample-player-jy1unw` at `b85ab4e`:
`tools/rb_play.py`, with `tools/rb_tx_load.py` and `tools/rb_rx.py`. The player was not changed.

**Afterwards the faults were fixed** as far as a program can; see [RB_PLAY.md](../RB_PLAY.md). The text below is about the
player as it was. `test_04` was replaced by class `BothDead` in `tools/test_rb_tx_safety.py`.

**Everything here ran against a simulated radio on a 4-core x86-64 cloud computer.** Nothing ran on a Raspberry Pi
or a Radioberry. "Read" means found by reading the code only. "Unproven" means nobody has shown it.

## Verdict

The normal ways out are sound: 456 injected exceptions, and 72 signals at random moments of a run
(26 of them while keyed), all ended unkeyed or cut.
**The last line of defence is weak.** The cutoff runs its command once and does not look at the result. If that
one try fails, the radio stays keyed and the log can say "fired".

Not ready for a first key-up until findings 1, 5, 6 and 12 are fixed. Not ready for an unattended hour until 2, 3, 4, 7, 8, 9,
10, 11 and 14 are fixed too.

## Findings, ranked

Lines are in `tools/rb_play.py` at `b85ab4e` unless another file is named. Each test is in
`tools/test_rb_play_review.py`; the number in its name is the finding.

### Must fix before the first key-up into a dummy load

| # | Fault | Where | Reproduce | Smallest fix |
|---|---|---|---|---|
| 1 | **The cutoff tries once.** If the command fails, or hangs, nothing else is tried and the radio stays keyed. A command that failed is logged as `"cutoff": "fired"` | `rb_tx_load.py:85-86`, `rb_play.py:349` | `test_01_*` (3 tests) | Loop: run with a 2 s time limit, exit 9 only on return code 0, else wait 0.5 s and try again. Tried on a copy: the 3 tests pass |
| 5 | **A file overwritten while it plays can go out above `--peak`.** The file is checked for changes once, before the first block (line 235). After that only full scale is refused (line 121). With `--peak 0.1` the test got 1.0 out, 20 dB more | 121, 235 | `test_05_*` | Refuse a block louder than the peak found in the scan. Tried on a copy: passes |
| 6 | **It keys again after the cutoff has fired.** By the author's own manual, the radio program then no longer resends the drive. The next power is unknown. It also keys when every received sample is zero | 268-286, 681-683 | `test_06_*` (2 tests) | Write "cut" to the state file and refuse until an option says that the driver and radio program were restarted. In `warm_up()`, refuse samples that never change |
| 12 | `--dummy-load-confirmed` does not mention the amplifier. The same option of `rb_tx_load.py` says "no amplifier" | 699 | `test_12_*` | Add "no amplifier" to the text |

### Must fix before an unattended hour

| # | Fault | Where | Reproduce | Smallest fix |
|---|---|---|---|---|
| 4 | **Both processes killed or paused: keyed for good.** `killall -9 python3`, the out-of-memory killer, a frozen service group or a hung Pi | 289-309 | `test_04_*` | Run it as a systemd service with the cut command in `ExecStopPost=`, and use the Pi's hardware watchdog. Unproven: what the FPGA does when the Pi resets. An external cutoff is the only full answer |
| 2 | **"Unkeyed" means only "samples still arrived".** If the radio program goes on sending but no longer takes packets, the player says `ok`, exit code 0, cutoff "not needed", with the radio keyed | 525, 530 | `test_02_*` | First find out on the bench whether received packets show the key state (see "First on the real radio"). If so, wait for it to clear, else cut. If not, write `"unkey_confirmed": false` |
| 3 | **A paused cutoff is not woken.** The check at line 318 reports a pause only once, and `keyed()` has used it up. If the radio also fails to confirm the unkeying, no cut comes. The player waits 10 s and exits 5 | 340-341 | `test_03_*` | Always send SIGCONT in `finish()`. Tried on a copy: passes |
| 7 | **The lock is on the state file.** With another `--state`, another user's home, or after the file was deleted, a second player starts. In 5 of 5 tries it made the first lose the stream, and the FPGA was reset. The second did not key, but only because the first one's stop packet spoiled its rate check. `rb_tx_load.py` and `rb_rx.py` take no lock at all | 583-587 | `test_07_*` (2 tests) | Lock something fixed, such as the abstract socket `rb_play.<port>`, in all the tools. Tried on a copy: passes |
| 8 | **A full disk, or a power cut at the wrong moment, wipes the rest period.** `book()` empties the file before it writes. An empty file counts as no rest | 609-614, 598 | `test_08_*` | Write a second file, then `os.replace()`, after fix 7 has moved the lock. Tried on a copy: passes |
| 9 | **There is no limit on the total.** `--max-key-seconds` is per file. 4 files under a 1 s limit gave 3.6 s of key time. At `--duty 0.9`, ten one-hour files are accepted with under 7 minutes of rest between them | 729-732, 741 | `test_09_*` | Compare the sum of all files with `--max-key-seconds`, or add `--max-total-seconds` |
| 10 | **Gaps in the signal are reported only at the end.** Three gaps early in an hour are not mentioned for an hour, and it plays on | 497-500, 663 | `test_10_*` | Stop at the first underrun unless an option allows it. Do not print while keyed: a blocked terminal would hold up the packets |
| 14 | **It runs at normal priority** and can be paged out. See question 5 | 725 | Question 5 | Real-time priority for the player, a higher one for the cutoff, and `mlockall` |
| 11 | **Slow drift of the receive delay overfills the radio, and the player reports success.** A 2 ms jump counts as lost samples; coming back at 0.5 ms a second is not counted. The buffer overflowed once in 5 simulated minutes and 4 times in 20. No underrun, no late packet, exit code 0 | 412-416 | `test_11_*` | Measure the delay against one fixed smallest delay, not against the last second. **The drift pattern is made up**; whether a Pi does this is unproven |

### Can wait

| # | Fault | Where | Smallest fix |
|---|---|---|---|
| 13 | `--cut-command true` switches the cutoff off, and neither the screen nor the log shows it (`test_13_*`) | 708, 650 | Put the command in the log and warn when it is not the default |
| 15 | Key time can pass `--max-key-seconds` by 0.1 % + 1 s, and by 2 s more if only the cutoff is left. For 3700 s: about 3705 and 3707 s (read) | 533-534 | Take it off the limit at line 730 |
| 16 | `--dum` is accepted for `--dummy-load-confirmed` | 696 | `allow_abbrev=False` |
| 17 | A WAV with a damaged chunk, or a sidecar nested very deeply, ends in a traceback. It happens before key-up, so it is safe | 157 | Catch `RuntimeError` too |
| 18 | The author's tests do not notice 12 removed safety features (question 6) | `test_rb_play.py` | One test for each |

## 1. Ways to stay keyed

Times are from the event to the first unkeyed packet, or to the cut command being started. "Most" is measured or, where it
says so, read from the code. The time the real `sudo` and `pinctrl` need is not included and is unproven.

| Event while keyed | Unkeys? | How | Most, seconds |
|---|---|---|---|
| Exception at any line after key-up (152 lines, 3 kinds, 456 runs) | Yes | Unkeys; the cutoff fires when the fault is in the unkeying | Next step, or 0.5 |
| SIGINT, SIGTERM, SIGHUP, at any stage, also during unkeying | Yes | A flag is read at each packet | 0.03 (read); the program ends 0.63 after the signal |
| SIGQUIT, SIGKILL | Yes | Cutoff: its pipe closes | 0.01 |
| Player paused (SIGSTOP, Ctrl-Z) or hung | Yes | Cutoff | 0.51 |
| Cutoff killed first | Yes | Player: the next beat fails | 0.02 |
| Cutoff never started | Not keyed | The fork or the first beat fails before key-up (read) | - |
| Cutoff paused | Yes | Player checks once a second. **But see finding 3** | 0.72; 1.05 (read) |
| **Both killed** | **No** | - | **For ever** (finding 4) |
| **Both paused** | **No** | Unkeys only if resumed | **For ever**; watched for 6 |
| Cut command not on the disk at the start | Not keyed | Refused; for the default also when `sudo` would ask for a password | - |
| **Cut command fails or hangs when needed** | **No** | - | **For ever** (finding 1) |
| SD card hangs | Player: yes | Read-ahead runs out, then the stall limit | 4.4 (read) |
| **SD card hangs and the player stalls on it** | **No** | The cutoff must load `sudo` from the same card (read) | **For ever** (findings 1, 14) |
| Full disk | Not keyed | The log or state file cannot be written before key-up | - |
| Full, closed or blocked output pipe or terminal | Yes | Nothing is printed while keyed. With a blocked pipe the program hangs afterwards, unkeyed | No delay |
| Clock step from NTP | Yes | Only `monotonic` and `boottime` are used for limits; the wall clock is only written down (read) | No delay |
| File cut short while playing | Yes | Read error, up to 3.9 s of read-ahead later | 4 (read) |
| File overwritten while playing | Plays on | Finding 5 | - |
| Radio program silent or gone; also when it restarts, since it then waits for a start packet | Yes | Player stops after 0.5 s; unkeying is not confirmed, so the cutoff fires | 0.51 to unkeyed packets, 1.05 to the cut |
| **Radio program sends but takes nothing** | **No** | - | **For ever** (finding 2) |
| A second client starts | Yes | The first player loses the stream, then as above. Between, both send key states. What the real radio program does is unproven | 1.05 (read) |

## 2. More power than asked

- **Yes, by an overwritten file** (finding 5), up to full scale.
- **Yes, possibly, after a cut** (finding 6).
- **The first-session fault: unproven.** The unkeyed session before each key-up follows CHARACTERIZATION.md. Nobody has
  measured that it cures the fault. Assume that the first key-up may be 20 dB too strong.
- Drive: nothing found. It is limited to 0 to 255; PA, tuner and filter bits are refused in each packet.
- Scaling, NaN and infinity: nothing found. NaN and both infinities are refused in the scan and again in `wire()`. A file
  with the wrong format in its sidecar goes out as noise, at no more than the asked peak.
- WAV chunks: nothing found. Odd, extra, repeated and trailing chunks, a wrong data size, float and extensible
  files: 14 cases, each played right at the asked peak or stopped before key-up.
- Start and end: no sample above the asked peak. There is no ramp, so a file that starts at full level starts with a click. Whether
  the filters in the FPGA overshoot on such a step is unproven.
- Without `--peak` the file goes out as it is, which can be full scale. That is documented.

## 3. Passing the limits

| Way | Key time | Duty |
|---|---|---|
| Restarting the program | One file at a time, no total (finding 9) | Holds |
| Killing it while keyed | Holds | Holds: the whole file is booked before key-up (no test covers this) |
| Restarting the Pi | Holds | Holds: only time since the start counts as rest |
| Losing, deleting or editing the state file, or `--state` | Holds | **Passed** (findings 7, 8). Damaged text is refused, but an empty file means no rest |
| Clock step | Holds | Holds (read) |
| Two copies | Refused with one state file. With two, nothing refuses the second; in 5 tries only luck kept it from keying (finding 7) | **Not enforced** between them (finding 7) |

The total planned length has no limit at all (finding 9).

## 4. Refusal rules

- Dummy load: cannot be left out. A shortened option is accepted (finding 16). It is a promise; nothing measures the load.
- Amplifier: **not mentioned** at the confirmation (finding 12), only in the manual.
- Frequency: 1.8 to 30 MHz always holds; no option gets around it. It is not a limit to bands or licences.
- Cutoff: `--cut-command` can replace it with a command that does nothing (finding 13).

## 5. Is 55 to 60 ms enough?

**Not shown to be.** A pause that long is rare on an idle Linux computer, but there is no guarantee, and one in an hour
is enough. Causes on a Pi: a busy processor, a slow SD card when memory was paged out, heat, and the radio program itself.

| Pause | The signal | Is the user told? |
|---|---|---|
| Up to about 55 ms | Nothing changes | Counted as late |
| 60 to 500 ms | The last sample repeats as a steady carrier at that sample's level. The notes say that the transmitter turns off after 12 ms: unproven. Then the file goes on, late | Only when the file ends: exit code 6 |
| Above 500 ms | The FPGA is reset and must be loaded again | Exit code 5 |

A 12 s file with the radio's side at real-time priority, 4 cores, no underrun in any run:

| Busy processes | Lowest buffer, normal priority | Lowest buffer, `chrt -f 10` |
|---|---|---|
| 0 | 53.9 ms | 54.7 ms |
| 4 | 54.1 ms | 53.5 ms |
| 8 | 51.6 ms | 53.3 ms |
| 16 | 48.2 ms, 7 packets late | 54.0 ms, none late |

**The smallest change that would help: real-time priority** (`chrt -f 10`, or `os.sched_setscheduler`), with the cutoff higher
than the player. It does not help against a slow card; `mlockall` does. More buffer is not to be had: only about 26 ms
of the 85 are left. These are single short runs, not on a Pi.

## 6. Are the simulated radio and the tests honest?

They are honest about what they are, but they prove less than "all tests pass" suggests. The real radio does these things and the
simulation does not:

- It stays keyed by itself and repeats the key state every 0.1 s. In the simulation a cut only makes a file. **No test
  shows that a cut ends a transmission.**
- It ignores settings in the first session and can be 20 dB too strong. The test checks the order of the sessions only.
- It does not resend settings it believes are set, so the drive can be wrong after an FPGA reset.
- It may turn off 12 ms after the buffer runs empty and then fill for 20 ms again. After an underrun, the player's and the
  simulation's idea of the buffer rest on the same notes, so they agree with each other and prove nothing.
- It may show its own key state in received packets. `rb_tx_load.py` counts that; the simulation never does it.
- Its program can stall, or drop packets sent to it. The simulated one takes every packet.
- The one-hour tests use made-up time and wait for the file reader. They test the arithmetic, not an hour of running.

**Removed features that no test notices.** Each was removed alone from a copy, and the author's 30 tests were run. All 30
passed all 12 times:

| Removed | Line |
|---|---|
| `check_keyed()`: refuses PA, tuner and filter bits and unknown registers | 440 |
| Refusal of a file changed since the check | 235 |
| Refusal when the unkeyed session was incomplete | 284 |
| Key input check just before key-up | 400 |
| Booking the rest before key-up | 660 |
| Noticing a paused cutoff | 319 |
| Permission check for the cut command | 629 |
| Check of the radio's sample rate | 432 |
| Limit on packets lost at once | 398 |
| Stop when the file reader stalls while keyed | 512 |
| Cutoff ignoring SIGINT, SIGTERM and SIGHUP | 302 |
| Upper frequency limit | 722 |

To repeat one, in a checkout of #11: `sed -i '/^        tx.check_keyed(p)$/d' tools/rb_play.py`, then
`python3 -m unittest discover -s tools`.

## The tests of this review

```
RB_PLAY_TOOLS=/path/to/checkout-of-11/tools python3 tools/test_rb_play_review.py
```

17 tests, **all 17 fail** at `b85ab4e`. Each says what a safe player would do. On a scratch copy with the small fixes for
1, 3, 5, 7, 8 and 12, the 9 tests of those findings pass. The author's tests pass on it too, after one
change: `test_rb_play.py:446` states a file peak of 0.5 that is slightly below the real one, and fix 5 refuses that. `test_04` cannot pass by a change inside the
program alone. Without `rb_play.py` the file is skipped, as on main today. **Once #11 is merged, the
suite on main fails until the faults are fixed.**

Not done: anything on real hardware; a real clock step, memory shortage or hung SD card; the real `pinctrl`; and the fixes for
2, 4, 6, 9, 10, 11 and 14 were not tried.

## First on the real radio, for the operator

Fix 1, 5, 6 and 12 first. Then, with a dummy load, no amplifier, and the power switch in reach:

1. While only receiving, run the cut command by hand and see that the samples stop. Time it. Reload the driver
   and restart the radio program.
2. First key-up: a short file, `--drive 0 --peak 0.1`, and a load and meter that can take 20 dB more than expected.
3. Use `rb_tx_load.py` for 1 s and read `key_reported_packets`. Above zero means that the radio shows its key state, which
   finding 2 needs.
4. Kill the player with `kill -9` while keyed. See on a second receiver that the carrier ends, and time it.
