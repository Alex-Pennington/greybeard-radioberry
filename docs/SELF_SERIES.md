# The rest of the 99 hours, one after another

The Pi 4 sends one [modem hour](HOURS_99.md) after another and records itself, as in run 4 of the [trial](SELF_RECORD.md). No SDRplay.
A second program copies each hour to a store and looks for losses. **The next hour begins only after it has said "clean".**

**Status:** tested with a simulated radio, and the second program with the real recording of run 4. The series has not run on the Pi.

| Program | Where | What |
|---|---|---|
| [`self_series.py`](../tools/self_series.py) | the Pi | Starts `self_record.py` once for each hour, judges the files it leaves, waits for the receipt, deletes `tap.bin` |
| [`series_keeper.py`](../tools/series_keeper.py) | a computer that can log in to the Pi and the store | Copies, looks for losses, writes the receipt on the Pi, packs, decodes |

`self_record.py` is not changed. So drive 0, peak 0.1, the end checks and the independent cut timer are those of the trial, for every hour.

## Before the start

- The [restart steps](RB_PLAY.md#the-restart) and [the look at the timer's cut](SELF_RECORD.md#commands), as in the trial.
- The rule [before each key-up](SELF_RECORD.md#before-each-key-up): somebody has just looked at the load and the power. While it keys, one person has to be able to switch
  off the Pi's power.
- On the Pi: the signals (`MODE.wav` and `MODE.json`) in one folder. On the store: `MODE.json`, `MODE.bin` and `MODE.wav` in one folder, this `tools` folder, NumPy,
  `zstd`, and the unpacked decoder ([how it is built](hours21-decode/tools/build_bundle.sh)).
- From the keeper's computer `ssh -o BatchMode=yes USER@HOST true` must say nothing, for the Pi and for the store.
- **The radio program's log must be in memory.** `systemctl cat rb-host | grep StandardError` must end with a file in `/run`. Its transmit thread writes a line each second, and a slow SD card
  then empties the transmit buffer: this was the cause of the RF losses of [#32](https://github.com/Alex-Pennington/greybeard-radioberry/issues/32). An older installation needs
  `/etc/systemd/system/rb-host.service.d/log-in-memory.conf` with the three lines below, then `sudo systemctl daemon-reload` and, with nothing keyed, `sudo systemctl restart rb-host`.

```
[Service]
StandardOutput=append:/run/rb-host.out
StandardError=append:/run/rb-host.log
```

## Start

On the Pi:

```
S=~/hours-signals; D=~/self-series
O="--out-dir $D --tx-freq 10000000 --rx-gain -12 --skip-modes A,B,C"
~/tools/self_series.py $S $O --plan                                            # what is done, what is left, how long
~/tools/self_series.py $S --out-dir ~/rehearsal --tx-freq 10000000 --rx-gain -12 --modes 600S --rehearse --dummy-load-confirmed
```

`--skip-modes` names the modes that are recorded already; `--modes` names the only ones to send. A folder holds a rehearsal or a real series, not both.

The real series runs as a service, so that a lost connection does not end it. Once: change the user and the folder in [`self-series.service`](../tools/self-series.service), copy it
to `/etc/systemd/system/`, run `sudo systemctl daemon-reload`. Then:

```
echo "SELF_SERIES_ARGS=$S $O --transmit --expected-dbfs -70.5 --dummy-load-confirmed" | sudo tee /run/self-series.env
sudo systemctl start self-series; journalctl -fu self-series
```

`--expected-dbfs` is the level of a good tone shot at this gain: -70.5 at gain -12 in the trial.

**This command is refused at the first start in a new folder and after each restart of the Pi.** Look at the load and the power first, each time. Only then add `--restarted-ok` before
the closing quote, for this one start. Do not keep it in a command that you will paste again: it is what stops a start after a power failure that nobody noticed.

**It never starts by itself.** After a restart of the Pi the options are gone too.

On the keeper's computer, folders from the home folder of that user or from `/`:

```
tools/series_keeper.py --pi USER@PI --pi-dir self-series --store USER@STORE --store-dir DIR --store-tools DIR --bundle DIR --set DIR
```

## Pause, stop, look

On the Pi. All of them let the hour that is on the air come to its end.

```
~/tools/self_series.py status ~/self-series
~/tools/self_series.py pause ~/self-series        # wait after this hour, with no radio, player or timer
~/tools/self_series.py stop ~/self-series         # end after this hour
~/tools/self_series.py resume ~/self-series       # take both back. After stop also: start the service again
```

To stop **now**: `sudo systemctl stop self-series`. If `self_series.py` was killed and the hour still runs (`status` says so), that command does nothing. Then:

```
pkill -TERM -f '[s]elf_record.py'
```

With both, the player unkeys, the hour is lost, the timer stays armed and resets the FPGA. Restart the Pi after that. **If the radio does not stop: switch off the power.**

## What happens

At every start:

1. It refuses if an earlier hour still runs, another series uses the radio, or a `self-*` timer is armed. With `--transmit` also for everything that `self_record.py` refuses.
2. After a restart of the Pi, and for a new folder, it wants `--restarted-ok`: power was lost, so somebody has to look at the bench first.
3. Hours that ended while it was not there are judged and get their receipt.
4. The player's rest after an earlier hour. 60 s receive only: the samples change, no gap, 47,900 to 48,100 per second. If not, nothing is keyed.
5. One tone shot. **Each one, the first too, must be within 6 dB of `--expected-dbfs`.** If not, it stops. A folder keeps this value: another one is refused there.

For each mode, in the order of the numbers:

1. PAUSE and STOP. Room for the hour and 5 GB more. SHA-256 of the WAV. The player's rest. PAUSE and STOP again.
2. `self_record.py` sends and records the hour.
3. The hour is good if: every exit code is 0; 0 underruns, lost samples, gaps and missing or dropped packets; the timer was taken away; the level came back; the transmission was heard,
   within 6 dB of what is expected.
4. It waits for the receipt. If the receipt has the SHA-256 of this hour's `tap.bin` and says "clean", the hour counts, and only `tap.bin` is deleted on the Pi.

**The expected level.** The player gives every file the same peak as the tone shot, so a modem signal is weaker by its crest factor. The player's check measures that. For run 4 this gives
-74.2 dBFS, and -74.2 was received. It is calculated from `--expected-dbfs`. In the 99 signals the 2 s that are measured differ from the whole file by up to 0.5 dB.

The keeper calls an hour clean if: the copy, read back from the disk, has the right SHA-256; no packet is missing; no packet came more than 12 ms after the one before; no gap; nothing clipped; the noise before the signal is
at least 25 dB below it, because a fall could not be seen otherwise (run 4: 32 dB; the weakest signals, D12: about 29 dB); the time on the air is the length of the file within 60 ms; and from 0.5 s after the start to the end no 1 ms window of the I/Q is more than 20 dB below the median, **unless the sent file has the same dip**.

That last part is needed. The signals' own deepest 1 ms windows, below the median:

| Signals | Deepest |
|---|---|
| All with constant level (PSK), short files, and 600S and C3200US for the whole hour | 1.7 dB |
| C6400L, D8S, whole hour | 10.8 dB |
| C8000L, D9L, whole hour | 13.4 dB |
| C9600L, C9600M, D10L, D10U, whole hour | 16.0 dB |
| D12U, D12S, D12L, whole hour | **19.3 dB** |

With the noise of the receiver a D12 hour can pass 20 dB without any loss. The keeper then lays that second of the sent file over the recording and compares window by window.

After the receipt, while the next hour is sent, the store packs `tap.bin` with `zstd -3`, unpacks it again to compare the SHA-256, deletes the raw file, and decodes.
**If the decoder does not say `EXACT`, the keeper writes STOP on the Pi**: the series ends after the hour that is on the air.

**Decoding may not fall far behind.** If an hour could not be packed or decoded, or more than 2 clean hours wait for their decode, the next hours are still copied and looked at, but a clean one gets no
receipt. The reason is in the keeper's output and in `keeper-status.json` on the store. What failed is tried again; only after "no result" of the decoder the keeper has to be started again.

The keeper does not log in to the Pi while an hour is on the air, except for a moment when a decode has ended, to write the result.

## After a stop

`status` shows the reason. It is in `STOP` in the folder. **A fault is never repeated by itself.** When the cause is found: `resume --after-fault`, then the same command. A mode whose hour does not count is sent again.

| STOP says | Do |
|---|---|
| `exit code`, `cutoff`, `the level did not come back` | Read `run.json` and `player.log` of the hour. If the timer was left armed: wait until it has acted, restart the Pi |
| `underruns`, `lost`, `missing`, `dropped`, `falls of the level`, `waits of more than` | A loss: what the series looks for. Keep the recording. The count of clean hours begins again |
| `level while keyed`, `tone shot was received at` | Look at the load, the cable and the drive ([why](SELF_RECORD.md#after-every-start-of-the-pi)). Do not go on before it is explained |
| `receive only did not pass` | Nothing was keyed. Usually the FPGA was reset: restart the Pi |
| `no receipt` | Look at the keeper's output or `keeper-status.json`: network, space on the store, a decode that failed. The hour is not lost |
| `another SHA-256` | Delete that receipt; the keeper writes it again |
| `not decoded exactly` | The recording was clean, the decoder failed. Look at `decoded/` on the store. The mode is sent again if you go on |
| `could not be decoded` | The decoder gave no result, for example without enough memory. Start the keeper again: it tries again |
| `GB free` | Make room. `--plan` shows recordings of hours that do not count, with the command to delete them. Nothing else deletes them |

If `status` or `--plan` says `WARNING: ... NOT EXAMINED FOR A LOSS`, the hour has no whole `run.json`: power was lost, a program was killed, or the file is damaged. Nothing has judged it.

### An hour that can never be decoded

It holds all later receipts. To give it up: end the keeper. On the store, move the hour out of the way; its recording is kept. NAME is its folder, `self-...`:

```
mkdir -p DIR/given-up; mv DIR/NAME DIR/given-up/
```

On the Pi, say that it does not count. Then the mode is sent again, and **the count of clean hours begins again after this hour**:

```
echo '{"exact": false, "line": "given up"}' > ~/self-series/decoded/NAME.json
```

Start the keeper again, then `resume --after-fault` and start the service. Without the second command the hour still counts, although nothing has decoded it.

### `--expected-dbfs` was mistyped

The folder keeps the wrong value and refuses the right one. Use a new `--out-dir`, with `--restarted-ok`, and give it to the keeper as `--pi-dir`. The store's folder can stay the same. **The new folder counts
from 0.** If hours were sent in the old one, let the keeper finish them first, name their modes in `--skip-modes`, and keep the old folder: its `status` still shows its count.

### If something is killed or the power fails

| Event | What happens |
|---|---|
| The connection to the Pi is lost | Nothing. The service goes on, and the keeper tries again every 30 s. Without a receipt for 4 hours the series stops |
| `self_series.py` is killed | `self_record.py` goes on alone: the hour ends, the player unkeys, the checks are done, and only then is the timer taken away. The next start counts this hour |
| `self_record.py` is killed too | The player is a program of its own and should end the hour and unkey. In any case the timer stays and resets the FPGA about 30 s after the planned end |
| The Pi restarts | Nothing starts. The hour is not counted, its `tap.bin` is kept. Do the [restart steps](RB_PLAY.md#the-restart), look at the bench, and only then give the command with `--restarted-ok`. `status` warns of the hour that was cut off |
| The keeper is stopped or killed | Start it again. A copy that was not finished begins again |

## Clean hours in a row

**18 are needed** before the losses of [#32](https://github.com/Alex-Pennington/greybeard-radioberry/issues/32) count as cured ([why](SELF_RECORD.md#how-many-clean-hours-until-the-rf-losses-count-as-cured)). `status` shows the count of this
folder. A loss sets it to 0. An hour that a person or a crash cut short is left out. The clean hours of the trial are not in it.

## Time and space

Calculated from the lengths of the 78 signals that are left, C4800S to D13L, and the times of run 4:

| Part of an hour | Time |
|---|---|
| On the air | 3600.5 to 3605.6 s |
| Rest at duty 0.9. The copy, the look for losses and the receipt are meant to fit in it | 400 s |
| The player's check of the file | 58 s |
| Before and after: noise, level, start and end | 25 s |
| SHA-256 of the WAV | 10 s, estimated |
| **Together** | **68.3 min, 88 % on the air** |

**78 modes: 78.0 h on the air, 88.7 h in all, 3.7 days**, without stops. Each start takes about 1.5 minutes more.

- **Pi:** `tap.bin` 1.43 GB for each hour, for one hour at a time. An hour needs 6.5 GB free. What stays is 30 MB an hour, 2.3 GB for 78. The 78 signals are 27 GB.
- **Store:** 0.82 GB for each hour (`tap.bin` packed to 55 %), 64 GB for 78, and 4 GB for the hour in work. With the reserve of 10 GB: **78 GB free at the start**. With less than 10 GB free (`--store-free-gb`) the keeper copies nothing and gives no receipt.
- **Keeper, measured on an x86 computer with run 4:** reading back and looking for losses 25 s, packing 19 s, decoding 6.4 minutes with 3.9 GB of memory. The copy is not in it:
  both folders were on one disk. At 100 Mbit/s it takes about 2 minutes. [Other modes](HOURS_99.md#what-the-live-receivers-do-with-a-whole-hour) take up to 30 minutes to decode.

## Not proven

- The series on the Pi with the real radio: anything longer than one hour, the temperature after many hours, how long the copy takes on the Pi's network.
- That the player ends its hour when `self_series.py` and `self_record.py` are both killed. In a rehearsal the simulated radio ends with `self_record.py`, so only the timer was seen to act.
- That the keeper's login after a decode, while an hour is on the air, disturbs nothing.
- Dips of D12M and of the modes that were not measured for a whole hour. They are compared with the sent file too.
- Losses that the keeper calls clean. **Only the decoder can see these:** any loss in the first 0.5 s of the signal (65 ms were tried there); up to about 34 ms missing at the very start or end,
  because the length may differ by 60 ms; a fall of less than 20 dB, or shorter than a millisecond.
- Everything that [the trial cannot prove](SELF_RECORD.md#what-this-trial-cannot-prove): the receiver hears the board, not the connector.
