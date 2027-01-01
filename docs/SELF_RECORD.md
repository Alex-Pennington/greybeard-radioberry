# Trial: the Radioberry records its own transmission

Can the [99 hours](HOURS_99.md) be sent and recorded by the Pi 4 alone, without the SDRplay? This page is the plan and the pass rules.
**The rules were written before the first run and are not changed after it.** Status, 2026-12-31: runs 2 and 3 failed first, because
the player's own calculation stalled the radio program. After the correction (#36) runs 2, 3 and 4 passed: the hour of 600S decoded with every bit right.
That makes 2 clean hours in a row. Numbers: [#35](https://github.com/Alex-Pennington/greybeard-radioberry/issues/35).

## How

`tools/rb_play.py` transmits, as in the 21 recorded hours. The radio program sends the received samples to it over the Pi's own network
(127.0.0.1). `tools/rb_tap.py` listens there and saves them. It sends nothing, and the player does not know of it.
RF-IN stays empty: the receiver hears what leaks across the board from the transmitter.
Many hours one after another: [SELF_SERIES.md](SELF_SERIES.md).

## What the 21 recorded hours already say

- **The player's `silent_loss_samples` are real.** In all 21 hours the time on the air equals the length of the file within 0.03 s
  ([on_air_s and length_s](hours21-decode/work)). With 64,701 to 107,037 samples counted wrongly, the player would have sent
  too much, the radio's buffer would have overflowed, and the hours would be 1.3 to 2.2 s too short. So the *receive* stream had that many
  samples missing, about 1000 to 1700 holes of 63 samples (1.3 ms) in an hour if each hole is the smallest the player counts.
- With such holes no modem hour can be judged from this recording. The transmission was not harmed by them.
- 10 minutes of receive only lost nothing ([PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md)). In the 21 hours the SDRplay and its recorder ran on the same Pi.
  Whether the holes come from transmitting or from that load is **not known**. Run 2 answers it.
- The test tone is 1233 Hz and not 1000 Hz. If the radio's transmit buffer overflows it drops 3072 samples
  ([notes](RB_PLAY_NOTES.md)). At 1000 Hz that is exactly 64 cycles, so the phase would show nothing. At 1233 Hz it is a step of -32 degrees; a hole of 63 samples is -137 degrees.

## Runs

10 MHz, drive 0, peak 0.1, 50 ohm load on RF-OUT, no antenna, no amplifier, RF-IN empty. About 2.5 hours in all.

| Run | Signal | Key time | Pass |
|---|---|---|---|
| 0 | Receive only, 60 s, after every start of the Pi | 0 | Samples change, no gap, rate 47,900 to 48,100 |
| 1 | `rb_tx_load.py`, tone, 5 s, at receive gains -12, 0, 12, 24 dB, lowest first; stop at the first that clips | 4 x 5 s | A gain exists with 0 clipped samples, peak at most -6 dBFS, and at least 40 dB signal to noise in 3 kHz |
| 2 | Tone 1233 Hz, 5 minutes | 300 s | Player exit code 0; 0 silent loss, 0 sequence gaps, 0 packets lost by the tap; no phase step above 15 degrees; no 1 ms window more than 20 dB below the median |
| 3 | The same tone, 1 hour | 3600 s | The same |
| 4 | `hour-600S`, decoded on another computer | 3601 s | The first valid try gives `EXACT`: right mode, one burst, end of message, 2,160,000 bits, none wrong, missing or extra |

The gain for runs 2 to 4 is the lowest one that passes run 1. 40 dB is the level at which CI proved the live receivers for a whole hour; 600S itself needs far less.
The first and last second of a tone are not judged for phase or level.

### What each result decides

| Result | Meaning | Next |
|---|---|---|
| Run 1 has no good gain | The receiver cannot hear itself well enough | Stop. The Pi alone cannot do it this way |
| Run 2 or 3: holes, the level never falls | Receive samples are lost while keyed. The recording is not usable for modem hours. The cause is not the SDRplay's load | Run 3 is still done: a fall in level can be seen between holes. **Run 4 is not done**: it would fail for this known reason and prove nothing |
| Run 3: a fall of more than 20 dB, 40 to 70 ms | The RF loss of [#32](https://github.com/Alex-Pennington/greybeard-radioberry/issues/32), without the SDRplay or its load: it comes from the Radioberry side | Report the phase step across it, the calculated buffer, and the Pi's load at that time. Run 4 is not done |
| Run 3: a phase step of about -32 degrees, no fall | The transmit buffer overflowed and dropped 3072 samples | Report. Run 4 is not done |
| Run 3 passes | One clean hour. See below for how little that says about #32 | Run 4 |
| Run 4 is not exact | Look at the recording at the first missing bit | Report. No second try without a reason from the recording |

A run that ends by a fault of the test itself (tap or disk) is not counted and may be repeated once. All runs are in the report, these too.

## Commands

On the Pi, as its user, after the [restart steps](RB_PLAY.md#the-restart) if it was restarted. `T` is a copy of `tools` at the reviewed commit; `~/tools` stays as it is.

```
T=~/self-record/tools; D=~/self-record/runs; mkdir -p $D
$T/rb_play_tones.py ~/self-record --hz 1233 --seconds 300
$T/rb_play_tones.py ~/self-record --hz 1233 --seconds 3600
python3 -m unittest discover -s $T -p "test_self_record.py"                      # simulated radio
$T/self_record.py ~/self-record/tone_300s_1233hz.wav --out-dir ~/self-record/rehearsal --tx-freq 10000000 --dummy-load-confirmed --rehearse
```

The rehearsal must end with `ok` and a cancelled timer. It shows that `sudo`, the timer and the recorder work on this Pi, without keying the radio.

**Before run 1, once, with nothing keyed: see that the timer's cut works.** In a second login arm it by hand for 10 s, then receive for 30 s:

```
sudo systemd-run --unit=cut-check --on-active=10 --timer-property=AccuracySec=100ms /usr/bin/pinctrl set 27 op dl
$T/rb_rx.py --freq 10000000 --gain -12 --seconds 30 --out $D/cut-check.iq
```

It must say `every sample is -1`. If not, stop here. Then do [the restart](RB_PLAY.md#the-restart), and run 0 again.

Run 0:

```
$T/rb_rx.py --freq 10000000 --gain -12 --seconds 60 --out $D/run0.iq
```

**If run 0 does not pass, the procedure ends here. Key nothing.**

Run 1, once for each gain `G`, lowest first:

```
$T/self_record.py --tone-shot --tx-freq 10000000 --rx-gain G --out-dir $D --dummy-load-confirmed
$T/tone_check.py RUN/shot.iq --tone 1233
```

`RUN` is the folder that the last line of `self_record.py` names.
The tone shot arms its own timer of 60 s and keys only if the timer is armed. It takes the timer away only after its end checks.
`--rehearse` does the same with the simulated radio.
A result `did not hear the transmission` is expected if the gain is too low: the FPGA is reset, so do what follows, then try the next gain.

**After every exit code but 0 and 2, in all runs:** wait until the timer has cut, do [the restart](RB_PLAY.md#the-restart), set `T` and `D` again, do run 0 and
[a tone shot](#after-every-start-of-the-pi). For runs 2 to 4, `exit_code` is in `run.json`. With exit code 2 nothing was sent.

Runs 2, 3 and 4, with the gain chosen in run 1. `setsid nohup` keeps a lost connection from ending the hour, and `tail -F` shows what the runner says:

```
setsid nohup $T/self_record.py FILE --out-dir $D --tx-freq 10000000 --rx-gain G --dummy-load-confirmed > $D/last.log 2>&1 &
tail -F $D/last.log
```

The runner also shows the player's warnings there. In a real run, a player without real time priority or locked memory is stopped, and the run ends as a fault.

**While the radio keys, one person has to be able to switch off the Pi's power.**

`self_record.py` fixes drive 0 and peak 0.1. A systemd timer resets the FPGA about 30 s after the latest planned end once the player has written its log.
If the runner dies while the player still reads the file, the timer acts up to about 15 minutes after the end of an hour.
The timer is taken away only if the player ended well, the level received while keyed was at least 12 dB above the level before, and the level afterwards is back at the noise.
A good result reads `no carrier heard after the end`. That is not proof that the radio unkeyed.
The pass rule for run 2 and 3 reads the player's own exit code, `player_exit` in `run.json`. A run that says exit code 6 had underruns.
The runner refuses a real run while a `self-*`, `hours-*` or `bench-*` timer is active.
If the player ends by a signal, gives no report or does not say that no cut was needed or that its cut succeeded, the runner resets the FPGA at once.

To stop a run early:

```
pkill -TERM -f '[s]elf_record.py'
```

The player unkeys, the timer stays armed and the Pi has to be restarted. If the player is not gone after 5 s:

```
pkill -TERM -f '[r]b_play.py'
```

If that fails too, **switch off the power**.

### After every start of the Pi

The real drive level may not be known after a start. The radio program sends only registers that differ from its own start values, so "drive 0" may never be sent.
This is read in the source and not proven; it may be the cause of [issue 6](https://github.com/Alex-Pennington/greybeard-radioberry/issues/6).

So after every start of the Pi, do a tone shot at the chosen gain and compare its keyed level (`level_keyed_dbfs` in `run.json`) with that of the first one.
**Stop if they differ by more than 6 dB.** The load must stand 20 dB more than expected.

On the analysing computer, after copying the run's folder:

```
tools/rb_tap.py convert RUN/tap.bin OUT                                            # I/Q and audio
tools/tone_check.py OUT --tone 1233 --tap RUN/tap.bin                              # runs 2 and 3
python3 -I tools/hours_decode.py BUNDLE hour-600S/600S.json OUT/AUDIO.wav WORK     # run 4
```

For run 4 the audio files are joined first, as in [the decode of the 21 hours](hours21-decode/README.md). The signal is the CI artifact `hour-600S`; its SHA-256 must be that of the recorded
hour (`204a741f...`, [600S.json](hours21-decode/work/600S/600S.json)). The decoder is built from the same modem commit as for the 21 hours, 7277795, so that a different result comes from the bench and not from the decoder.

## What this trial cannot prove

There is no second receiver and no second clock.

- **Frequency and clock.** Transmitter and receiver run from the same oscillator and tune from the same clock. A wrong frequency, drift or phase noise of
  the oscillator cancels out. The SDRplay hours had a real offset of 9 to 10 Hz and a clock difference; these have none, so they are an easier test for the receiver.
- **What leaves RF-OUT.** The receiver hears a leak on the board, not the connector. A bad connector, cable or load, the power, and harmonics do not show.
- **Faults common to both sides.** If the radio's clock or program stops for both, the recording can look unbroken. The Pi's clock beside each packet shows a
  stop of the whole stream, but not its content.
- **The end of a transmission** is seen by the same radio that is being tested.
- One 600S hour says nothing about the other 98 modes.

## How many clean hours until the RF losses count as cured

21 hours had 5 losses, about one in 4 hours. **One clean hour proves almost nothing: without any cure, about 79 of 100 hours would be clean.**

- If the old rate were exactly 5 in 21 hours: 13 clean hours in a row leave a 5 % chance that nothing changed.
- The old rate is itself uncertain. Allowing for that, comparing 0 losses in N hours with 5 in 21, **18 clean hours in a row** are needed for the same 5 %. This is the figure to use.
- 18 clean hours show that the rate fell, not that it is zero. The 99-mode test needs 99 clean hours.

They have to be hours like the ones that will count: same player, Pi, load on the Pi and signal level. Any loss starts the count again.

## Restore plan

Before the first run the state of the Pi is written down: the four `rb-*` units (active, enabled), the commit and SHA-256 of `~/tools`,
free disk space, `~/.rb_play_rest.json`, and priority limits. New tools go to their own folder, `~/self-record/tools`; `~/tools` is not changed.
The ALE scan is stopped with `run_ale.sh stop` only if it runs, not disabled.

After the last run, or whenever the trial is broken off:

1. No key: the last unkeyed receive session is back at the noise level (no carrier heard), no `rb_play`, `rb_cutoff` or `rb_tap` process, no `self-*` or `hours-*` timer.
2. Copy the recordings to the computer that analyses them, compare SHA-256, then delete them on the Pi. They are not published.
3. Units back as they were. If the FPGA was cut: restart the Pi, then receive for 60 s.
4. Compare with the state written down before. Leave the Pi running.

The SDRplay, its computer and the station services are not touched at any point.

## Before each key-up

Alex has said **in this session** that the Pi has power and that the load is on RF-OUT. A file, an older day or another session does not count. After a break in which
somebody may have been at the bench, he is asked again.
