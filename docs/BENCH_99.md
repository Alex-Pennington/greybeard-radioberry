# Bench test: 99 modem modes over a cable

The Radioberry sends one short burst in each of 99 modes of MIL-STD-188-110 (13 serial, 31 Appendix C, 55 Appendix D at 3 kHz).
An SDRplay on the same Pi 4 records them through a cable and an attenuator. The recording is cut into bursts, decoded, and
compared with the data that was sent. These are test signals, not traffic.

**Status: rehearsed on the station's Pi 4, with a simulated radio and receiver** ([result](#the-rehearsal-on-the-pi)). This bench has never been
wired, and nothing has been transmitted for it. What the player did on the real radio is in
[RB_PLAY.md](RB_PLAY.md#results-on-the-real-radio).

## Wiring

RF-OUT of the Radioberry, cable, attenuator, cable, antenna input A of the SDRplay. No antenna, no amplifier, nothing on RF-IN.

- **Never connect the SDRplay straight to RF-OUT**, not even for a short test.
- **Nobody has measured the output power of this radio.** No Radioberry document gives it either
  ([parts/radioberry.md](parts/radioberry.md)). Choose the attenuator from a measured level, not from a guess.
- The most the receiver may get: SDRplay names a "0dBm (1mW) maximum RF power level appearing at the RSP antenna input"
  (<https://sdrplay.com/device-repairs/>, read 2026-12-24; a page for all RSP models). No RSP2 data sheet was found on their site.
- The attenuator is the radio's 50 ohm load. It must stand 100 times (20 dB) the measured power, because the first session after loading
  the driver can be [about 20 dB too strong](https://github.com/Alex-Pennington/greybeard-radioberry/issues/6).

## Measure first

1. **Output power.** Put the dummy load and a power meter on RF-OUT, without the SDRplay. Do steps 1 and 2 of
   [RB_PLAY.md](RB_PLAY.md#first-steps-on-the-real-radio) with the same frequency, `--drive 0` and `--peak 0.1` as below. Write the power
   down as P, in dBm. The tone is the peak: the modem bursts have the same peak and 4 to 6 dB less mean power.
2. **Attenuator: at least P + 30 dB.** That leaves 20 dB for the fault above and 10 dB to spare below 0 dBm. If you raise
   `--drive` or `--peak`, measure again. From `--peak 0.1` to `1` is 20 dB.
3. **Received level.** Send one mode (below, with `--modes D3S`), then:

   ```
   tools/bench_sim.py levels RUN/rx-TIME RUN/sent.jsonl      # RUN/rx-TIME-00000.wav without the "-00000.wav"
   ```

   It prints the level and the signal-to-noise ratio of each burst. **Aim for 40 dB or more in 3 kHz**, no overloads and no clipped samples.
   Set it with `--lna-state`, `--if-gain-reduction` and `--audio-gain-db` ([SDRPLAY.md](SDRPLAY.md#use)), not with less attenuation than step 2 allows.

## The signal set

CI makes it (workflow `bench-99`, artifact `bench-99-signals`, kept for 90 days): 99 WAV files and `manifest.json` with mode, data seed,
length and SHA-256 of each. The modes, the transmitters and the data come from
[recording-decode](https://github.com/Alex-Pennington/greybeard-pi-cluster/tree/main/workloads/mars-suite/recording-decode) of the cluster project.
Do not commit the files. On a computer with `gh`, then copy the folder to the Pi:

```
gh run download RUN_NUMBER -R Alex-Pennington/greybeard-radioberry -n bench-99-signals -D bench-99-signals
```

Every file is a whole number of the player's packets (126 samples), and the runner refuses any other file. `rb_play.py` adds
silence only after the last sample of a file. An earlier version padded the last block it read from a WAV file, which put up to
2.6 ms of silence about 11 ms before the end of a WAV file of another length; in the simulation 15 modes then failed, all
Appendix D, most of them in the last block.

## Run

On the Pi, after P1 to P6 of [RB_PLAY.md](RB_PLAY.md#prepare). `10000000` is the test frequency.

```
S=~/bench-99-signals
~/tools/bench_run.py $S --plan
~/tools/bench_run.py $S --rehearse --dummy-load-confirmed --tx-freq 10000000 --out-dir ~/bench --modes 600S,C3200S,D3S
~/tools/bench_run.py $S --transmit --dummy-load-confirmed --tx-freq 10000000 --out-dir ~/bench --antenna A
```

- `--plan` only checks the files and prints the length.
- `--rehearse` uses a simulated radio on a free port, never 1024, and a simulated receiver. **It cannot reach the real radio.** The cut timer is
  really armed, but runs `/usr/bin/true`. Add `--real-receiver` to record from the SDRplay instead, which then hears no burst.
- `--transmit` is the real radio. The runner never adds `--dummy-load-confirmed` itself: with it you state that the attenuator is on RF-OUT.

**The whole run takes about 58 minutes**, 26 of them keyed (calculated from the files at `--duty 0.5` and 10 s between bursts). The longest key time is 34 s.

**Someone must be at the power switch all that time.** The player's cutoff and the runner's timer are both on the Pi. If the Pi hangs, nothing
unkeys the radio.

Before each file the runner arms a systemd timer that resets the FPGA, and takes it away only when the player ended with exit code 0. It stops the
whole run at any other exit code, if the recorder ends, if the timer fired, or on Ctrl-C. **After a stop the timer still fires**, within about a minute.
Then [restart the Pi](RB_PLAY.md#the-restart), find the cause, and go on with the command that the runner names, for example `--from D5M`. Each run has its own
folder with recording and schedule; cut each one by itself.

## Cut and decode

The recording is private: it does not go to GitHub. Copy the run's folder from the Pi, then follow
[the cluster's page](https://github.com/Alex-Pennington/greybeard-pi-cluster/tree/main/workloads/mars-suite/recording-decode/tools) with `sent.jsonl` as the schedule:

```
python3 -B cut.py RUN/rx-TIME CUT --schedule RUN/sent.jsonl
```

The 13 ultra-short modes of Appendix D (`D1U` to `D13U`) have the mode `null` in the schedule, because the cluster's `limits.py` refuses their names. The seed
says which mode it was. Where the modem's programs may run, this decodes all segments and names every mode that failed:

```
python3 -I tools/bench_decode.py BUNDLE bench-99-signals CUT/segments OUT --need 99
```

## What counts as a pass

- The runner ends with exit code 0. The recorder reports 0 gaps, 0 overloads and 0 clipped samples. `cut.py` ends with 0.
- A mode passes if its burst was found in the right mode, every bit is right, none is missing or extra, and the end of message was found.
- The bench passes with 99 of 99. One burst per mode shows that the mode works. It does not measure an error rate.

## What the simulation showed

The samples are those that the player puts into its packets, its audio filter included. Then a calculated cable and receiver: level falling by 6 dB from the first
burst to the last, 20 Hz frequency offset, 50 ppm clock error, white noise, a schedule that is wrong by 1.5 s. Then the real `rx_record.py`,
`cut.py` and decoder.

**99 of 99 modes decoded exactly, on arm64 and on x86**, at 43 dB for the first burst and 37 dB for the last. The rehearsal, with
systemd's own timer and three modes in real time, also passed on both.

The lowest signal-to-noise ratio at which each mode still decoded exactly, in steps of 3 dB, **one burst per step**, so good to about 3 dB. Mean power of the burst
against the noise in 3 kHz, same offsets, x86, without the recorder and `cut.py`:

| dB | Modes |
|---|---|
| -9 | D0S D0M D0L |
| -6 | 75L D1U D1S D1M D1L |
| -3 | 75S 150L 300L D2U D2S D2M D2L |
| 0 | 150S 300S 600S 600L D3U D3S D3M D3L |
| 3 | 1200L D4U D4S D4M D4L D5U D5S D5M D5L |
| 6 | 1200S C3200US C3200VS C3200S C3200M C3200L D6U D6S D6M D6L D13U D13S D13M D13L |
| 9 | 2400S 2400L C3200VL |
| 12 | C4800 (all six) D7U D7S D7M D7L |
| 15 | C6400 (all six) C8000S D8U D8S D8M D8L D9U D9S |
| 18 | 4800S C8000US C8000VS C8000M C8000L C8000VL C9600US C9600S D9M D9L D10M D10L |
| 21 | C9600VS C9600M C9600L C9600VL D10U D10S D11U D11S D11M D11L |
| 27 | D12U D12S D12M D12L |
| 30 | C12800US |

## The rehearsal on the Pi

2026-12-24, the station's Pi 4, all 99 modes in real time with `--rehearse`: a simulated radio and a simulated receiver. **Nothing was transmitted.**

- 99 of 99 bursts sent, exit code 0, 0 underruns, 0 gaps.
- `cut.py` made 99 segments. **They were not decoded.**
- One mode was also run with `--real-receiver`.
- The player was the version before the correction of the silence at the end of a file (see [The signal set](#the-signal-set)). The corrected player then passed three modes.

A second full rehearsal the same day, with `--real-receiver` and the corrected player, **stopped at mode 49 of 99 (`D1S`)**: the player had a gap of 2,216
samples in its signal and ended with exit code 6. 48 bursts were sent, and nothing was transmitted. The runner's memory grew in this mode, from 47 to 130 MB
in three modes, because it kept a simulated signal that nobody read. It no longer makes that signal. That the memory caused the gap is likely, not proven.

## Not proven

- Everything about the bench itself: output power, received level, noise, distortion of the transmitter, overload of the receiver.
- The runner with the real radio (`--transmit`), and all 99 modes on the Pi with the corrected player. With `--real-receiver` no full rehearsal has passed yet.
- The decoding of a recording made on the Pi.
- An hour on the real radio. The longest transmission so far is 50 s.
- Whether the SDRplay hears the radio past the attenuator. If signal leaks around it, the level does not follow the attenuator.
