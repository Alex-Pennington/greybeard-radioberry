# Playing prepared files into a dummy load: tools/rb_play.py

`rb_play.py` plays prepared test signals of up to one hour through the
Radioberry on a Raspberry Pi 4.

**Status: it has keyed the station's real radio, on a Pi 4, into a dummy load, at drive 0 and peak 0.1, for up to 50 s**
([results](#results-on-the-real-radio)). No power was measured. Everything else here was tested against a simulated radio, which copies what [the notes](RB_PLAY_NOTES.md) found in the upstream source ("the notes" below:
`docs/RB_PLAY_NOTES.md`, from reading only; nothing in them was run). The notes cover gateware 73.3; the board reports 73.4. So whatever
rests on them is unproven on this board, unless the results say otherwise.

A [first safety review](reviews/2026-12-23-rb-play-safety.md) found 18 faults and a [second one](reviews/2026-12-23-rb-play-safety-2.md)
14. They are fixed here as far as a program can fix them. What is left is under
[What the cutoff cannot do](#what-the-cutoff-cannot-do).

## Results on the real radio

2026-12-24, one Radioberry on one Pi 4, 10 MHz, dummy load, drive 0, peak 0.1. A second timer on the Pi stood ready to cut in every
run. An SDRplay RSP2 on the same Pi listened to what leaked from the load. The steps are those of
[First steps](#first-steps-on-the-real-radio).

| Test | Result |
|---|---|
| All tests of `tools/` on this Pi | 213 of 213 passed |
| Player killed with `kill -9` while another program received, nothing keyed | FPGA reset pin low after 0.09 s, first try. The receiver reported `all -1` |
| Step 2, 5 s tone | Exit code 0, no underrun. The tone was about 1000 Hz above the set frequency and ended after 5 s |
| Step 3, does the radio show its key? | **No.** `key_reported_packets` 0. The radio's own receiver heard the signal only while it was keyed |
| Step 4, player killed while keyed | Reset pin low after 0.035 s, first try. The SDRplay heard the signal end |
| Step 4, player stopped while keyed | Cut on the first try, 0.52 s after the stop |
| Step 5, player and cutoff both killed | systemd cut: pin low 0.1 s later |
| Step 6, 50 s tone | Exit code 0, no underrun, no gap, lowest buffer 46.6 ms. The SDRplay heard 50 s without a break, then silence |
| Player to a **simulated** radio for 1 hour while the SDRplay recorded on the same Pi | No underrun, no gap, lowest buffer 24.2 ms, 0.14 processor seconds per second, 41.5 MB. 36 °C at most, no throttling |

What they do not show:

- **The output power.** The SDRplay hears only a weak leak from the load.
- In the test with the stopped player the tone stops with the player. Only the pin and the cutoff's log show that the cut worked.
- A cut with a hung SD card. An external cutoff: there is none yet.
- One hour on the real radio, any other drive or peak, and any other board.

## Use

```
tools/rb_play.py --check FILE                       # reads the file, prints its levels, uses no radio
tools/rb_play.py --dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.5 FILE [FILE ...]
```

`10000000` is a placeholder. For each file the player reads it once in full, waits out the rest period, runs
an unkeyed receive session, keys, plays, unkeys and writes a log. It stops at the first file that fails.

| Option | Meaning |
|---|---|
| `--dummy-load-confirmed` | Required: a 50 ohm load is on RF-OUT, and there is no antenna and no amplifier. Options cannot be shortened |
| `--drive` | 0 to 255, default 0. The radio uses the top 4 bits. **Drive 0 still transmits** |
| `--peak` | Scales the file so that its largest sample magnitude is this, up to 1. Without it the file is sent as it is |
| `--max-key-seconds` | Refuses a file that could stay keyed longer. That is its length, plus 0.1 %, plus about 3.3 s: the latest moment at which the cutoff acts. Default 60, at most 3700 |
| `--max-total-seconds` | The same limit for all files of one command together. Default: the value of `--max-key-seconds`; at most 3700 |
| `--external-cutoff-confirmed` | Required above 60 s of key time in all. [What it promises](#an-external-cutoff) |
| `--restarted-after-cut` | Required once after the cutoff has fired: the driver and the radio program were restarted. It says which cut it cleared. Do not leave it in a command that you repeat |
| `--max-underruns` | Stops at the next gap in the signal after this many. Default 3; 0 stops at the first |
| `--duty` | Largest keyed share of the time. Default 0.5, at most 0.9. At 0.5, one hour keyed is followed by one hour of rest |
| `--log-dir` | Where the logs go. Default: the current directory |
| `--state` | File that keeps the rest period between runs. Default `~/.rb_play_rest.json` |
| `--cut-command` | What the cutoff runs. Default: the FPGA reset of `rb_tx_load.py`. Any other command gives a warning and is in the log. Both programs refuse to key if it is not found or would need a password |

Exit codes: 0 done, 1 interrupted, 2 refused or a radio or file error, 3 key input active, 4 packet refused,
5 the cutoff fired or failed, 6 one or more underruns. **After exit code 5 read the message**: it says whether the radio may still be keyed.

## Files

- **Audio:** a WAV file, 48000 Hz, mono, PCM of 16, 24 or 32 bits. It is sent as upper sideband: the player
  makes the analytic signal, so a 1000 Hz tone comes out 1000 Hz above the set frequency.
  **Passband: flat within 0.1 dB from 300 to 3300 Hz, 6 dB down at 200 and 3400 Hz**, and more than 50 dB down
  at 100 and 3500 Hz. A file that loses more than 3 dB in this filter is refused.
- **I/Q:** 48000 samples per second, interleaved I and Q, with a sidecar named `FILE.json`:
  `{"rate": 48000, "format": "ci16_le", "mirrored": false}`. Formats: `ci16_le` (32767 is full scale) or
  `cf32_le` (1.0 is full scale). It is not filtered.

Prepare I/Q the right way up: a positive frequency is above the set frequency. The radio mirrors what it
transmits ([CHARACTERIZATION.md](CHARACTERIZATION.md)), and the player corrects that once, in `wire()`.
`"mirrored": false` states that the file has not been corrected already. Recordings made by `rb_rx.py`
are mirrored and are refused.

**Level.** The peak is the magnitude of I + jQ. A file with a peak above 1 is refused, because it would
clip. The peak of audio is taken after the filter, so audio close to full scale can be refused; use `--peak`.

## Pacing

Receive and transmit run from the same clock in the radio (the notes, from `radio.v`; not confirmed on
gateware 73.4). So the player sends one packet for each packet received, and does not use the Pi's clock
for the pace.

The radio's own buffer is all there is to bridge a pause of the Pi. It holds 85 ms. The player keeps it at
59 ms, because a buffer that overflows drops samples.

| Count in the log | Meaning |
|---|---|
| `underruns` | Times the buffer ran empty, as calculated by the player. Each is shown on the terminal at once, unless the terminal is blocked. The fourth ends the file. Any underrun gives exit code 6 |
| `late_packets` | Packets sent when the buffer was 10 ms or more below the plan |
| `sequence_gaps`, `missing_packets` | Received packets lost between the radio program and the player. The pace allows for them |
| `silent_loss_samples` | Samples the radio program seems to have lost without a gap: the delay of the packets grew by 0.7 ms or more and stayed so for 5 s. The pace allows for them. A delay that comes back within 5 s is not counted |
| `lowest_buffer_ms` | The lowest calculated buffer level |

The radio does not report underruns or overruns, so these counts are the player's calculation. It cannot
see an overrun. In the simulation one kind of delay still overfills the buffer about once in 10 minutes: a jump of 2 ms
that takes 10 s to come back. Such slow changes look like the difference between two clocks. Whether a Pi does
this is unproven.

## Safety

- The PA, tuner and filter bits cannot be set.
- **One program at a time.** `rb_play.py`, `rb_tx_load.py`, `rb_rx.py` and every other tool here that uses
  `rb_rx.Receiver` take the same lock. The second one is refused. Programs from elsewhere do not take it.
- **Before every key-up** there is an unkeyed 0.5 s receive session, because the first session after
  loading the driver transmits about 20 dB too strong ([issue 6](https://github.com/Alex-Pennington/greybeard-radioberry/issues/6)).
  If it does not complete, or its samples never change, the player does not key. It works around the fault and does
  not cure it. That a receive-only session is enough has not been measured.
- A file that gets louder after the check is stopped.
- SIGINT, SIGTERM, SIGHUP (a dropped SSH session) and errors all unkey first.
- The player unkeys if it is still keyed about 1 s after the planned end.
- **Cutoff:** a separate process resets the FPGA if the player dies, stalls for 0.5 s, cannot confirm that
  the radio still answered while unkeying, or is keyed about 3 s past the end planned from the file's
  length. For one hour both limits get 3.6 s more. If the cutoff process dies, is paused or starts to cut, the player
  unkeys. The process is called `rb_cutoff`, so ending the player by its name spares it.
- The rest period also holds between runs and after a killed player. After a restart of the Pi it counts
  from the start. Deleting the state file ends it.

### When the cutoff fires

It repeats the cut command until one try succeeds, with 2 s for each try. **It never gives up**, also after the player has
ended. It tries first and reports then; a blocked terminal or a hung SD card does not delay a try. At most 5 tries may hang
at the same time: then it waits until one of them ends, and goes on warning every 2.5 s. Until a try
succeeds the radio cannot be used by another tool, and each failed try is shown on the terminal and written to `rb_play_<UTC>.json.cutoff.log` (`rb_tx_load.py`: `OUT.cutoff.log`). When you read
`THE CUT COMMAND FAILED`, **switch off the radio's power**.

The log keeps two facts apart, because a command that succeeded does not prove that the radio stopped:

| In the log | Meaning |
|---|---|
| `cut_command_succeeded` | `true` or `false`; `null` if no cut was needed. `cutoff` is `fired` only if it is `true` |
| `samples_after_cut` | `stopped` or `constant`: the cut worked. `STILL ARRIVING`: the radio may still be keyed. `had stopped before the cut` or `all -1 already before the cut`: this shows nothing about the cut, so the radio may still be keyed |

If the player itself was killed, nobody looks at the samples; the cutoff's log only tells about the command.

**After a cut** the player and `rb_tx_load.py` refuse to key. Restart the driver and the radio program, then add
`--restarted-after-cut` once. The radio program does not resend registers it believes are set, the drive included
(the notes), so without the restart the next power is unknown. The mark is `/dev/shm/rb_cut.1024`; a restart of the
Pi clears it, so after that the option is not needed. A cut command run by hand leaves no mark.

### Was it really unkeyed?

`unkey_confirmed` in the log is `true` only if the radio showed its key state in the packets it sent while keyed, and
then no longer. **The station's radio does not show it** ([results](#results-on-the-real-radio)): there it is always `false`, and the player
always says `not confirmed`. After a cut the radio seems to show it, falsely: a cut FPGA reads as all ones,
the key flag too. So packets whose samples are all -1 never count as showing the key, nor as unkeyed. If they come while the player
is keyed, or at its end, the cutoff acts: the FPGA has lost its program, and nothing shows that the radio unkeyed first. If it does not, the log says
`false`, with the reason in `unkey_reason`, and the exit code can still be 0: then the player knows only that samples
still arrived while it unkeyed. The terminal says `the end of the transmission is not confirmed`: look at the second
receiver or the meter each time. If the radio does show it, the check works without any change, and a radio that
still shows its key is cut.

### Priority and memory

The player asks for real-time priority 10 for itself and 20 for the cutoff, and locks the memory that both use.
If the system does not allow it, it says so before key-up, and in the log (`real_time_priority`, `memory_locked`), and
plays on at normal priority. To allow it, see [Prepare](#prepare), step P5.

If whoever starts the player already has real-time priority and the cutoff cannot get its own, the player gives the inherited one up:
it never runs above its cutoff.

The cutoff starts the cut command with a real `fork()`, so that a start that hangs does not freeze the cutoff too. Python 3.11.2, the one
on the Pi, did freeze. This was tested with a locked file on cloud computers, not with a hung SD card. The station's Pi grants both the priority and
the locked memory; that they help there is unproven. With locked memory and real-time priority, 50 starts of an empty command took 3.0 ms each to its end, 3.4 ms at most, on a cloud
arm64 computer (2.5 and 2.9 ms on x86). Before, it was about 0.8 ms. On a Pi this is not measured. `python3 tools/test_rb_tx_safety.py CutAlone` prints it. The `sudo` and `pinctrl` programs are still read
from the SD card, so **a hung card can stop the cutoff**.

### What the cutoff cannot do

It runs on the same Pi. **If the Pi hangs completely, or both processes are killed or paused, the radio may stay
keyed for good.** The notes suggest that the transmitter turns off 12 ms after its buffer runs empty; that is
unproven, so do not rely on it. Stay at the bench while it transmits, with the power switch in reach.

Three things outside the player help, each against more than the one before:

| | Helps when | Does not help when |
|---|---|---|
| [The systemd unit](#the-systemd-unit) | Both processes are killed, or run too long | systemd or the Pi hangs |
| The Pi's hardware watchdog | The whole Pi hangs: it restarts it | Unproven: whether the FPGA unkeys when the Pi restarts |
| [An external cutoff](#an-external-cutoff) | Always | Not built yet |

**The external cutoff is the only full answer.** The hardware watchdog is switched on with `RuntimeWatchdogSec=15` in
`/etc/systemd/system.conf`, as root, and a restart. That this works on this Pi is unproven. Test it with the radio
unkeyed first.

### The systemd unit

[`tools/rb_play.service`](../tools/rb_play.service) runs the player as a service. After every end but exit code 0, systemd
runs the cut command itself (`ExecStopPost=`), again and again until it succeeds. It also stops a run after `RuntimeMaxSec=`,
300 s as delivered, which has to cover checking, resting and playing. On the station's Pi, with both processes killed while the
radio was keyed, it had the reset pin low 0.1 s later. The rest of this section was tested with systemd 255 on the
development computer, with a simulated radio and a stand-in for `pinctrl`.

**When the cut command keeps failing:** the player's own cutoff, if it is alive, tries first. After 3 s
(`TimeoutStopSec=`) systemd's command joins in. After at most 9 s more, systemd stops looking after the unit and shows it as
`failed`, but both go on trying, without limit, until a try succeeds or the Pi is restarted. Neither systemd nor anything else starts
them again if they are killed. So when `journalctl -u rb_play` says `THE CUT COMMAND FAILED`, do not wait: **switch off
the radio's power**. systemd's command has no more than one try at a time.

To install it, see [step 5](#step-5-kill-both-processes-at-once). For each run:

```
echo "RB_PLAY_ARGS=--dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.1 --log-dir $HOME/radio-test $HOME/radio-test/tone_5s.wav" | sudo tee /run/rb_play.env
sudo systemctl start rb_play; sudo journalctl -fu rb_play
```

The options are deleted at the start, so each run has to be confirmed again. The FPGA is also reset after a refused file
or a `systemctl stop`; that is on purpose, and needs a restart of the Pi each time.

### An external cutoff

`--external-cutoff-confirmed` allows more than 60 s of key time in one command. **With it you promise that a device
outside the Pi, with its own timer and supply, takes the transmitter's power away when the Pi hangs, and that you
have seen it do so.** The program cannot check it. The systemd unit and the watchdog are not such a device. The 60 s are
for one command: they do not add up over several.

An external cutoff, also needed before any amplifier run without someone at the bench, would need:

- its own processor or timer circuit and its own supply, with nothing shared with the Pi;
- a changing signal from the player, not a level, so that a stuck pin counts as a stall;
- its own longest key time, set by hand, that software on the Pi cannot change;
- an output that removes the amplifier's supply or bias, and is off without power or without the signal;
- a latch: once it has cut, only a person can reset it.

None has been built.

## Log

One JSON file per transmission, `rb_play_<UTC>.json`: file name, SHA-256, level, drive, key, stop and unkey
times, samples sent, the counts above, the cut command and what came of it, `unkey_confirmed`, priority, result, processor
and memory use. It does not hold the
frequency. A log that says `started: no end was recorded` belongs to a player that was killed.

## Minimum hardware

**Measured** means on the cloud computer used for development (x86-64, 2.1 GHz Xeon, 4 cores, Python 3.13)
against the simulated radio.

**Measured on the station's real Pi 4** (Bookworm 64-bit, Python 3.11.2, NumPy 1.24.2), still with a simulated radio or signal:

| What | Figure |
|---|---|
| `rb_play_selftest.py`: underruns | 0 |
| Longest pause of the player that it survived | 55 ms; 60 ms gives an underrun |
| Processor seconds per second of signal | 0.088 |
| Memory | 41 MB |
| Recorder (`rx_record.py`) with a synthetic source: processor seconds per second | 0.016 |
| Recorder, memory with a full 30 s buffer | 47 MB |
| One hour, while the SDRplay recorded on the same Pi: underruns, lowest buffer | 0, 24.2 ms |
| The same: processor seconds per second of signal, memory of the player | 0.14, 41.5 MB |

To get the player's figures on another computer:

```
tools/rb_play_selftest.py
```

It takes about a minute, opens no real radio and prints the figures as one JSON line.

| Need | Audio (16-bit WAV) | I/Q (`ci16_le`) | Kind |
|---|---|---|---|
| Processor seconds per second of signal | 0.052 | 0.049 | Measured |
| The same on a Pi 4 | 0.088 for the self-test | 0.088 for the self-test | Measured on the Pi, see above |
| Peak memory of the player | 43 MB | 39 MB | Measured; the same for 1 minute and 1 hour |
| Disk rate while playing | 96 kB/s | 192 kB/s (`cf32_le` 384) | Measured; `cf32_le` calculated |
| File size for 1 hour | 346 MB | 691 MB (`cf32_le` 1.4 GB) | Calculated |
| Check before playing, for 1 hour | 51 s | 46 s | Measured with four checks at once; expect minutes on a Pi |
| Longest pause of the player without an underrun | 55 to 60 ms | 55 to 60 ms | Measured; 59 ms calculated |
| Longest disk pause without an underrun | 3.9 s | 3.9 s | Calculated; 2 s was tested |

| Part | Minimum | Kind |
|---|---|---|
| Processor | Pi 4. One core for the player and one for the radio program | Assumed |
| Memory | 1 GB. The station's Pi 4 has that and runs the driver and radio program ([PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md)); the player adds about 45 MB | 1 GB: seen on the Pi for receive only. Player: measured |
| Storage | Any SD card that reads 1 MB/s without pauses above 3.9 s, with room for the files | Calculated |
| Connection to the radio | The Radioberry on the Pi's 40-pin header. The player talks to the radio program on the same Pi only, at 127.0.0.1: 393 kB/s each way | Calculated |
| Clock | The Pi's own. An error of 100 ppm either way over one hour gave no underrun or overrun | Measured in the simulation |
| Operating system | 64-bit Raspberry Pi OS Lite, Bookworm: the only one this station's driver has run on. The player needs Linux, Python 3.9 or later and NumPy. Its tests pass on Python 3.11 with NumPy 1.24.2 and on 3.13 with 2.5.3 | Python 3.9: assumed. The rest: measured |
| Radioberry driver | Version 4.02 needs kernel 6.4 or later; `insmod` and `dtoverlay` need root | From PI4_FIRST_RECEIVE.md |
| Radio program | `/dev/radioberry` readable and writable, UDP port 1024 free. Its processor and memory use | Use: unproven, not measured |
| Cutoff | `pinctrl`, and `sudo` for it without a password. The player checks both before it keys | From `rb_tx_load.py` |

**A smaller Pi.** A Pi 3 looks possible. A Zero 2 W may be possible; its 512 MB also has to hold the system and
the radio program. Both are assumptions: nothing was run on either, and whether this driver works on them is
unproven. What decides it is not the average load but the longest pause: every pause of the player and the radio
program together must stay below 59 ms for a whole hour. To find out, first see that the driver loads and `rb_rx.py`
receives for an hour without loss, then run the self-test while the radio program is also running. Look for
`cpu_seconds_per_second` below 0.5, no underruns, and a longest pause of 50 ms or more.

## First steps on the real radio

For someone who knows radio and not Python. Type each command exactly as it stands, on the Pi, as the user who will run the player.
**Do the steps in order. If what you see is not what "Look for" says, do what "If not" says and go no further.**
Steps 1 to 6 have been done once on the station's radio: [results](#results-on-the-real-radio). Do them again on any other. 10 MHz stands for the test frequency; use the same one in all steps.

### At the bench

- A 50 ohm dummy load on RF-OUT. **No antenna, no amplifier.** Nothing on RF-IN.
- The load and the meter must take 100 times (20 dB) the power you expect.
- A second receiver, with an S-meter or a waterfall, that hears the load. Set it to 10 MHz upper sideband.
- One person at the power switch from step 2 on. **It must cut the power of the Pi and the radio together.** Whenever the
  second receiver hears a carrier that should not be there: switch off. Do not type anything first.
- Two terminals on the Pi, both logged in. They are called A and B here.

### Prepare

**P1. The programs are there and new enough.** In A:

```
cd ~ && ls -l ~/tools/rb_play.py ~/tools/rb_play_tones.py ~/tools/rb_rx.py ~/tools/rb_tx_load.py
```

- Look for: four lines, each beginning with `-rwx`.
- If not: the tools on this Pi are older than this page, or incomplete. Copy the whole `tools` folder again and start over.

**P2. The ALE scan is off, and the radio program is on.** It shares the radio. In A:

```
systemctl is-active rb-ale-scan rb-ale-engine rb-driver rb-host
```

- Look for: `inactive`, `inactive`, `active`, `active`, in this order.
- If one of the first two is not `inactive`: `sudo systemctl disable --now rb-ale-scan rb-ale-engine`, then look again.
- If one of the last two is not `active`: `sudo systemctl start rb-driver rb-host`, then look again. Still not: stop here;
  `sudo journalctl -u rb-driver -u rb-host -n 30 --no-pager` shows why.

**P3. The test files.** In A:

```
~/tools/rb_play_tones.py ~/radio-test
~/tools/rb_play.py --check ~/radio-test/tone_5s.wav ~/radio-test/tone_50s.wav
```

- Look for: the names of two files, then two lines that begin with `{"file": "tone_5s.wav"` and `{"file": "tone_50s.wav"`,
  both with a `"file_peak"` that begins with `0.50`. This uses no radio.
- If not: stop here and keep the message.

**P4. The programs work on this Pi, against a simulated radio.** Nothing is transmitted. In A:

```
~/tools/rb_play_selftest.py | tee ~/radio-test/selftest.json
python3 -m unittest discover -s ~/tools 2>&1 | tail -n 30 | tee ~/radio-test/tests.txt
```

- Look for: after about a minute, one line with `"underruns": 0` twice and `"longest_pause_survived_ms"` of 50 or more. Then,
  after 10 minutes on a fast computer and longer on a Pi, `OK` in the last line; `skipped` beside it is all right.
- If not: do not key. Keep both files in `~/radio-test`; someone who knows the program has to look at them.

**P5. Priority for the player.** So that a busy Pi does not hold up the cutoff. In A:

```
printf '%s - rtprio 20\n%s - memlock unlimited\n' "$USER" "$USER" | sudo tee /etc/security/limits.d/radioberry.conf
```

Then log out of both terminals, log in again, and in **both**:

```
ulimit -r; ulimit -l
```

- Look for: `20` and `unlimited`.
- If not: log out and in once more. Still not: stop here.

**P6. The radio receives.** In A:

```
~/tools/rb_rx.py --freq 10000000 --seconds 60 --out ~/radio-test/rx.iq
```

- Look for: after a minute, one line with `"sequence_gaps": 0`, `"measured_rate"` between 47900 and 48100, `"samples_at_end":
  "changing"` and `"result": "ok"`.
- If it says `the radio is in use`: another program or an old cutoff has it. `pgrep -af 'rb_|ale'` shows which. Go back to P2.
- If it says `no radio answered` or `the samples were constant`: do [the restart](#the-restart) once and try again. Still
  not: stop here.

### The restart

After every cut the radio has lost its program. Unloading the driver by hand does not bring it back, so restart the Pi:

```
sudo reboot
```

Wait a minute, log in to A and B again, then do **P2** and **P6** again (`--seconds 10` is enough). **Do not leave out P6:** the
first session after a restart can transmit 20 dB too strong, and P6 makes sure that the first one only receives.

### Step 1. The cut command by hand, while only receiving

This shows that the cutoff can cut. Nothing is transmitted. In A:

```
~/tools/rb_rx.py --freq 10000000 --seconds 40 --out ~/radio-test/step1.iq
```

It prints nothing yet. Within 10 seconds, in B:

```
sudo -K; time sudo -n pinctrl set 27 op dl; command -v pinctrl
```

- Look for in B: no error, `real` below `0m1.000s`, and `/usr/bin/pinctrl`.
- Look for in A: `rb_rx: every sample is -1: the FPGA was cut or is not loaded`, at once. Also good: `rb_rx: no samples for 3 s`, or, when
  the 40 s are over, `rb_rx: the samples were constant for the last ... s`, with about the time since you typed the command in B.
- Seen on the real radio: the command took 0.03 s, exit code 0, and it did stop the radio. The samples became -1, all of them, and 46 ms
  later the radio seemed to report an active key input (`C0=0x17`). Nothing was keyed: a cut FPGA reads as all ones. `rb_rx.py`
  then ended with exit code 3 and `key or PTT input active`; it now says what it is, with exit code 2.
- If A says `key or PTT input active`: take it as a real key input. Find what is connected to it, and do not go on before it is gone.
- If B says `a password is required`: the cutoff cannot work. On this Pi `sudo` should ask for none. Where it does, allow this one command,
  look for `parsed OK`, and do step 1 again:
  ```
  echo "$USER ALL=(root) NOPASSWD: /usr/bin/pinctrl set 27 op dl" | sudo tee /etc/sudoers.d/radioberry
  sudo chmod 440 /etc/sudoers.d/radioberry; sudo visudo -c
  ```
- If A ends after the 40 s with `"samples_at_end": "changing"`: **the cut command does not stop this radio. Do not key it.** Stop here.
- If `real` is 1 s or more: do the restart and step 1 once more. Still so: stop here.

Then do [the restart](#the-restart).

### Step 2. First key-up: 5 seconds

Hand on the power switch. In A:

```
~/tools/rb_play.py --dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.1 --log-dir ~/radio-test ~/radio-test/tone_5s.wav; echo "exit code $?"
```

About 2 s later the radio keys for about 5 s.

- Look for on the second receiver: one steady carrier, 1000 Hz **above** 10 MHz (a 1000 Hz tone in upper sideband), without breaks, that ends after
  about 5 s. **Write down its level, and the power on the meter.** Nobody has measured the power yet; every later step is compared with this one.
- Look for in A: `"result": "ok"`, `"real_time_priority": "yes"`, `"memory_locked": "yes"`, `"underruns": 0`, and `exit code 0`.
  The line `the end of the transmission is not confirmed` is normal on the station's radio, which does not show its key: look at the second receiver.
- If the carrier does not end: switch off.
- If the level is more than the load or the meter should get, or the tone is **below** 10 MHz: stop here.
- If the exit code is not 0: read the last line in A. With exit code 5, do the restart. Then stop here.
- If priority or memory say `NO`: go back to P5.

After each run the player makes you rest: `resting ... s (duty limit)`. Wait; it goes on by itself.

### Step 3. Does the radio show its key?

In A:

```
~/tools/rb_tx_load.py --dummy-load-confirmed --tx-freq 10000000 --rx-freq 9999000 --drive 0 --amp 0.1 --key 1 --out ~/radio-test/key.iq; echo "exit code $?"
```

- Look for on the second receiver: 1 s of carrier **on** 10 MHz itself, at the level of step 2. In upper sideband that is
  no tone; tune 1 kHz lower to hear it.
- Look for in A: `exit code 0`. Write down `key_reported_packets` and `unkey_confirmed`.
- `key_reported_packets` above 0 and `unkey_confirmed` `true`: this radio shows its key. From now on `not confirmed` is a warning to take seriously.
- `key_reported_packets` 0 and `unkey_confirmed` `false`: it does not. The player will always say `not confirmed`, and only the second
  receiver tells. This is no reason to stop. The station's radio is of this kind.
- If the exit code is not 0: stop here.

### Step 4. Kill the player while it is keyed

This is the test of the cutoff itself. Hand on the power switch. In A:

```
~/tools/rb_play.py --dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.1 --log-dir ~/radio-test ~/radio-test/tone_50s.wav
```

When the second receiver has heard the carrier for 5 seconds, first look, in B:

```
pgrep -af rb_play.py; pgrep -a rb_cutoff
```

- Look for: one line with `rb_play.py`, and one line with a number and `rb_cutoff`.
- If not: press Ctrl-C in A and stop here.

Then kill the player, in B, with a stopwatch:

```
pkill -9 -f rb_play.py
```

**Type exactly this. Do not use** `killall`, `pkill rb` or a kill with the number of `rb_cutoff`: they can end the cutoff
too, and then nothing unkeys the radio.

- Look for: **the carrier ends within about one second.** Then in A: `cutting: resetting the FPGA` and `the cut command
  succeeded, try 1`.
- If the carrier is still there after 3 seconds, or A says `THE CUT COMMAND FAILED`: switch off. Stop here.

Look at the cutoff's log too, in B. It has the same two lines:

```
cat "$(ls -t ~/radio-test/*.cutoff.log | head -n 1)"
```

Do [the restart](#the-restart). Then do step 4 once more with a player that hangs instead of one that is dead. Start it in A as above, look with the
two `pgrep`, and then in B:

```
pkill -STOP -f rb_play.py
```

- Look for: the same as before. The player stays in memory, stopped; the restart clears it away.

Do [the restart](#the-restart).

### Step 5. Kill both processes at once

With both dead only systemd is left to cut. Install the unit, in A:

```
sed -e "s|/opt/greybeard-radioberry/tools|$HOME/tools|" -e "s/^User=radio$/User=$USER/" -e "s/chown radio /chown $USER /" ~/tools/rb_play.service | sudo tee /etc/systemd/system/rb_play.service | grep -E '^User|^ExecStart='
sudo systemctl daemon-reload
```

- Look for: `User=` with your user name, and `ExecStart=` with your own `tools` folder.

Hand on the power switch. Start it, in A:

```
echo "RB_PLAY_ARGS=--dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.1 --log-dir $HOME/radio-test $HOME/radio-test/tone_50s.wav" | sudo tee /run/rb_play.env
sudo systemctl start rb_play; sudo journalctl -fu rb_play
```

When the second receiver has heard the carrier for 5 seconds, in B:

```
sudo systemctl kill -s KILL rb_play
```

- Look for: the carrier ends within about 4 seconds, and A shows `the cut command succeeded`. Ctrl-C ends the display in A.
- If the carrier is still there after 6 seconds, or A says `THE CUT COMMAND FAILED`: switch off. Stop here.

Do [the restart](#the-restart).

### Step 6. 50 seconds to the end

Record the second receiver if you can. In A:

```
~/tools/rb_play.py --dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.1 --log-dir ~/radio-test ~/radio-test/tone_50s.wav; echo "exit code $?"
```

- Look for on the second receiver: 50 s of steady carrier at the level of step 2, without a break, and then silence.
- Look for in A: `"result": "ok"`, `"underruns": 0`, `"sequence_gaps": 0`, `exit code 0`.
- If you hear breaks and A counts none: the player's counts are only calculated, and wrong here. Stop, and keep the recording.
- With exit code 6 the Pi was too slow or too busy. Stop here, and keep the log.

Keep the whole folder `~/radio-test`. It holds the result of every step.

### Step 7. Longer than 60 seconds: not yet

**Only with an [external cutoff](#an-external-cutoff) that is built and was seen to work.** Then 10 minutes, then one hour, with
`--external-cutoff-confirmed`. Watch the temperature of the radio and the load. There is no command here on purpose.

### Step 8. An amplifier: not covered

`--dummy-load-confirmed` rules it out. It needs its own review, low-pass filters and a load rated for the power at this duty.
