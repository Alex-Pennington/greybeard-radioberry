# Playing prepared files into a dummy load: tools/rb_play.py

Station: AAM402 / KY4OLB. `rb_play.py` plays prepared test signals of up to one hour through the
Radioberry on a Raspberry Pi 4.

**Status: tested against a simulated radio only.** It has never run on a Pi or keyed a real radio. The
simulated radio copies what [the notes](https://github.com/Alex-Pennington/greybeard-radioberry/blob/pool/radioberry-player-1223-9c23/docs/RB_PLAY_NOTES.md)
found in the upstream source ("the notes" below: `docs/RB_PLAY_NOTES.md` on the branch
`pool/radioberry-player-1223-9c23`). The notes cover gateware 73.3; the board reports 73.4. So whatever
rests on them is unproven on this board.

## Use

```
tools/rb_play.py --check FILE                       # reads the file, prints its levels, uses no radio
tools/rb_play.py --dummy-load-confirmed --tx-freq 10000000 --drive 0 --peak 0.5 FILE [FILE ...]
```

`10000000` is a placeholder. For each file the player reads it once in full, waits out the rest period, runs
an unkeyed receive session, keys, plays, unkeys and writes a log. It stops at the first file that fails.

| Option | Meaning |
|---|---|
| `--dummy-load-confirmed` | Required: a 50 ohm load is on RF-OUT and there is no antenna |
| `--drive` | 0 to 255, default 0. The radio uses the top 4 bits. **Drive 0 still transmits** |
| `--peak` | Scales the file so that its largest sample magnitude is this, up to 1. Without it the file is sent as it is |
| `--max-key-seconds` | Refuses a longer transmission. Default 60, at most 3700 |
| `--duty` | Largest keyed share of the time. Default 0.5, at most 0.9. At 0.5, one hour keyed is followed by one hour of rest |
| `--log-dir` | Where the logs go. Default: the current directory |
| `--state` | File that keeps the rest period between runs. Default `~/.rb_play_rest.json` |
| `--cut-command` | What the cutoff runs. Default: the FPGA reset of `rb_tx_load.py` |

Exit codes: 0 done, 1 interrupted, 2 refused or a radio or file error, 3 key input active, 4 packet refused,
5 the cutoff fired or failed, 6 played with an underrun.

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
| `underruns` | Times the buffer ran empty, as calculated by the player. Any underrun gives exit code 6 |
| `late_packets` | Packets sent when the buffer was 10 ms or more below the plan |
| `sequence_gaps`, `missing_packets` | Received packets lost between the radio program and the player. The pace allows for them |
| `silent_loss_samples` | Samples the radio program seems to have lost without a gap: the usual delay of a packet grew by more than 0.7 ms within a second. The pace allows for them. Slower loss is not seen |
| `lowest_buffer_ms` | The lowest calculated buffer level |

The radio does not report underruns or overruns, so these counts are the player's calculation. It cannot
see an overrun.

## Safety

- The PA, tuner and filter bits cannot be set.
- **Before every key-up** there is an unkeyed 0.5 s receive session, because the first session after
  loading the driver transmits about 20 dB too strong ([issue 6](https://github.com/Alex-Pennington/greybeard-radioberry/issues/6)).
  If it does not complete, the player does not key. It works around the fault and does not cure it. That a
  receive-only session is enough has not been measured.
- SIGINT, SIGTERM, SIGHUP (a dropped SSH session) and errors all unkey first.
- The player unkeys if it is still keyed about 1 s after the planned end.
- **Cutoff:** a separate process resets the FPGA if the player dies, stalls for 0.5 s, cannot confirm that
  the radio still answered while unkeying, or is keyed about 3 s past the end planned from the file's
  length. For one hour both limits get 3.6 s more. If the cutoff process dies, the player unkeys.
- The rest period also holds between runs and after a killed player. After a restart of the Pi it counts
  from the start.

**After the cutoff has fired**, restart the driver and the radio program before the next use. The radio
program does not resend registers it believes are set, the drive included (the notes).

### What the cutoff cannot do

It runs on the same Pi. **If the Pi hangs completely, the cutoff hangs too, and the radio may stay
keyed.** The same holds if something kills both processes at once, such as `systemctl stop`. The notes suggest that
the transmitter turns off 12 ms after its buffer runs empty; that is unproven, so do not rely on it. Stay at
the bench while it transmits, with the power switch in reach.

An external cutoff, needed before any amplifier run without someone at the bench, would need:

- its own processor or timer circuit and its own supply, with nothing shared with the Pi;
- a changing signal from the player, not a level, so that a stuck pin counts as a stall;
- its own longest key time, set by hand, that software on the Pi cannot change;
- an output that removes the amplifier's supply or bias, and is off without power or without the signal;
- a latch: once it has cut, only a person can reset it.

None has been built.

## Log

One JSON file per transmission, `rb_play_<UTC>.json`: file name, SHA-256, level, drive, key, stop and unkey
times, samples sent, the counts above, cutoff status, result, processor and memory use. It does not hold the
frequency. A log that says `started: no end was recorded` belongs to a player that was killed.

## Minimum hardware

**Measured** means on the cloud computer used for development (x86-64, 2.1 GHz Xeon, 4 cores, Python 3.13)
against the simulated radio. **No figure here was measured on a Pi.** Get those with:

```
tools/rb_play_selftest.py
```

It takes about a minute, opens no real radio and prints the figures as one JSON line.

| Need | Audio (16-bit WAV) | I/Q (`ci16_le`) | Kind |
|---|---|---|---|
| Processor seconds per second of signal | 0.052 | 0.049 | Measured |
| The same on a Pi 4 | 0.2 to 0.4 of one core | 0.2 to 0.4 of one core | Assumed: 4 to 8 times slower |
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

## First steps on the real radio, in order

Stop at the first step that does not pass. No amplifier until step 9.

1. Stop anything else that uses the radio: `tools/ale/run_ale.sh stop`. What two clients
   at once do to the unkeying is unproven.
2. Dummy load on RF-OUT, nothing on RF-IN, no amplifier. Someone at the bench with the power switch in reach.
3. On the Pi run `tools/rb_play_selftest.py` and the tests. Keep the JSON line.
4. Start the driver and the radio program. Run `tools/rb_rx.py` for 60 s: no gaps, `measured_rate` near 48000.
5. Try the cutoff command by hand while receiving: `sudo -n pinctrl set 27 op dl`. The samples must stop or
   turn constant. Then restart the driver and the radio program.
6. Prepare a 5 s file with a 1000 Hz tone. Run it through `--check`, then play it with `--drive 0 --peak 0.1`. On
   a second receiver: the tone is 1000 Hz **above** the set frequency, starts at the expected level and stops at
   the end. Do this once straight after loading the driver, to see whether the unkeyed session cures issue 6.
7. Repeat with a 60 s file and kill the player with `kill -9`. The carrier must stop within about a second, and
   the driver and radio program then need a restart. Do the same with `kill -STOP`.
8. Play 60 s, 10 minutes and then one hour. Each must end with exit code 0. For the first real check of the pacing, record the
   signal on another receiver and look for breaks: the player's counts are only calculated. Watch the
   temperature of the radio and the load.
9. Only then the amplifier, with low-pass filters and a load rated for the power at this duty, and starting again
   at step 6. Fit an external cutoff before any run without someone at the bench.
