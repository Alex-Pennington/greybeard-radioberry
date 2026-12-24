# An unbroken hour in each of 99 modem modes

`tools/hours_run.py` sends one unbroken transmission with 3,600 s of data in each mode of the [bench test](BENCH_99.md), over the same
cable and attenuator, and records each. After each hour it waits until another program has copied the recording to a store.

**Status: rehearsed in CI with a simulated radio, 20 s standing for the hour. It has not run on a Pi, and nothing has been transmitted with it.**

## Where the hour comes from

- JITC test procedures for MIL-STD-188-110B, Subtest 10, Table 10.4: "Send a 2047 test pattern from system A to system B (serial data) for
  1 hour."
- STANAG 4539 Ed. 1, Annex B, 4.6.3: "at least 60 minutes for 1.0E-5 BER".

So the data lasts 3,600 s. Preamble and end of message come on top.

## The signals

CI makes them: workflow `bench-99`, started by hand with the modes in `hours`. There is one artifact per mode, `hour-MODE`, kept for 90 days:

| File | What |
|---|---|
| `MODE.wav` | 48 kHz, 16 bit, mono, whole packets of the player. About 346 MB |
| `MODE.bin` | The data, byte for byte as given to the transmitter. A decoder compares against this file |
| `MODE.json` | The line of the manifest: mode, receiver, length, bytes, SHA-256 of both files, pattern, order of the bits, modem commit |

**Data:** the 2047-bit pattern of ITU-T O.153, x^11 + x^9 + 1. A shift register of 11 stages starts with all ones, its output is stage 11, and stages 9
and 11 added modulo 2 go into stage 1. The standard's test procedure does not print the polynomial; this is the reading of the modem's
own conformance runner. The pattern is unbroken **in the order in which the bits are sent**. The transmitters for serial modes and Appendix C send the lowest bit
of a byte first, the one for Appendix D the highest. So the data files of the two kinds differ. The end of message `4B65A5B2` is not in the pattern at any
bit; `bench_set.py` checks that for each file.

On a computer with `gh`, for one mode or several into the same folder:

```
gh run download RUN_NUMBER -R Alex-Pennington/greybeard-radioberry -n hour-600S -D hours-signals
```

All 99 are about 34 GB. Copy the folder to the Pi. The runner sends the modes whose files are there. Do not commit the files.

## Run

On the Pi, after P1 to P6 of [RB_PLAY.md](RB_PLAY.md#prepare):

```
S=~/hours-signals
~/tools/hours_run.py $S --plan --out-dir ~/bench
~/tools/hours_run.py $S --rehearse --dummy-load-confirmed --tx-freq 10000000 --out-dir ~/bench --modes 600S
~/tools/hours_run.py $S --transmit --dummy-load-confirmed --tx-freq 10000000 --out-dir ~/bench --antenna A --transfer-state DIR
```

The options for the radio and the receiver are those of [`bench_run.py`](BENCH_99.md#run). `--plan` prints what is done, what is left, and how long it takes.
It opens no radio and can be used while another `hours_run.py` works.

For each mode the runner:

1. waits until the recording of the hour before is in the store, checks the free space, and lets the player's rest pass;
2. compares the SHA-256 of the WAV file, makes the folder `hours-UTC-MODE` and starts the recorder;
3. arms a systemd timer that resets the FPGA, long enough for the player's check of the whole file, and starts the player;
4. when the check is over, about a second before key-up, puts a second timer in its place, which acts about 15 s after the latest planned end;
5. takes the timer away when the player ended, and closes the recorder.

The folder holds the recording with its sidecars, `sent.jsonl` (the schedule, one line; seed and bytes are `null` because the data is in the file), the player's and the
recorder's logs, `MODE.bin`, and `hour.json`, the line of the manifest.

## What does not count

- **Underruns** (player's exit code 6, and its cutoff was not needed): the hour is broken.
- **A gap in the recording inside the transmission**, or less than 0.2 s from it. A gap elsewhere is only told.
- A recording that the recorder did not close, for example after a power failure.

The reason is in `not-counted.jsonl` in the folder, except after a power failure. The mode is then sent again, at most twice; after the third time the runner stops. At
every other fault it stops at once, and the timer stays armed and resets the FPGA.

## How it goes on after a stop

**The same command.** The folders in `--out-dir` are the memory: a mode is done if one of them holds a whole hour of it. An hour that was stopped begins
anew. Rehearsals do not count as sent. Removing `sent.jsonl`, `hour.json`, `recorder.log` or the recorder's `-run.json` of a folder means that its mode is sent again. If the FPGA was reset,
[restart the Pi](RB_PLAY.md#the-restart) first.

## The store

The runner knows nothing about the store. `--transfer-state DIR` names a folder in which the program that copies the recordings reports:

| File | Meaning |
|---|---|
| `DIR/sent/NAME` | The recording folder `NAME` is in the store and verified. The next hour may begin |
| `DIR/refused/NAME` | It will not be copied. The runner stops and shows the text of the file |

It stops if neither is there after `--transfer-hours` (default 4). During the wait no radio, recorder or cut timer is active. With `--transmit` the option is
required; without it a rehearsal does not wait.

## As a service

A lost ssh connection ends a command, but not a service. Once: change the user and the folder in [`tools/hours-run.service`](../tools/hours-run.service), copy it to
`/etc/systemd/system/` and run `sudo systemctl daemon-reload`. Then:

```
echo "HOURS_RUN_ARGS=$HOME/hours-signals --transmit --dummy-load-confirmed --tx-freq 10000000 --out-dir $HOME/bench --antenna A --transfer-state DIR" | sudo tee /run/hours-run.env
sudo systemctl start hours-run
systemctl status hours-run; journalctl -fu hours-run      # what it does
sudo systemctl stop hours-run                             # unkeys, closes the recording, ends
```

It does not start by itself. A restart of the Pi deletes `/run/hours-run.env`, so the options have to be given again.

## Time and space

With `--duty 0.9`, the default here and the player's largest value, each hour is followed by a rest of 6.7 minutes. That is 67 minutes per mode, with 90 % of the time on
the air. **All 99 modes take about 110 hours, 4.6 days** (calculated), and longer by the player's check of each file and by every copy that takes longer than the rest.
The copy runs during the rest.

- Recording: 480 kB/s, 1.73 GB per hour of signal, 171 GB for all 99. The runner wants room for the next hour and 3 GB more, or it stops.
- Signals: 34 GB.

## What the live receivers do with a whole hour

In CI the file goes through the player's own filter and level, then a calculated cable: 40 dB in 3 kHz, 20 Hz frequency offset, 50 ppm clock error. The modem's own live receiver
gets it as fast as it reads. Synthetic signals, no radio and no recorder.

**Every bit was right in all 19 modes tried, on x86 and on arm64**, with one burst found and the end of message. The largest figure of the two:

| Modes | Receiver's memory | Its processor time |
|---|---|---|
| 75S 75L | 7.3 GB | 6 minutes |
| 150S 600S 2400S | 4.0 GB | 8 minutes |
| 2400L | 1.4 GB | 16 minutes |
| 4800S | 4.1 GB | 29 minutes |
| C3200US C3200VL C6400M C9600VL C12800US | 1.8 GB | 6 minutes |
| D0S D0L D1U D3S D7M D12L D13L | 0.12 GB | 3 minutes |

So a serial mode's hour does not fit into the memory of a Pi 4 with 1 GB, and 75 bps needs a computer with more than 8 GB (it ran with 16). The other 80 modes were made and checked by the player, not decoded.

## Not proven

- Everything on a Pi and with the real radio, above all an hour without an underrun. The longest transmission so far is 50 s.
- How long the player's check of an hour takes on the Pi. The runner allows a quarter of the file's length, and prints the time.
- The temperature of the radio at this share of time on the air.
- What the radio does if the whole Pi hangs while it is keyed. The player's cutoff and the timers are on the Pi.
