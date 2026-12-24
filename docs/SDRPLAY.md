# SDRplay receiver as a source for the recorder

`tools/sdrplay/sdrplay_iq` takes I/Q from an SDRplay receiver through API version 3, filters it down to 48, 96
or 192 kHz and writes it to stdout, with every loss reported at its place. `rx_record.py --source sdrplay` starts
it and records. **Receive only.**

> **It has run with one RSP2 on the station's Pi 4**, 2026-12-24: 3,660 s of I/Q and audio while the player sent to a simulated radio
> on the same Pi, with 0 gaps, 0 overloads, 0 clipped samples, 7 files and 2.8 ppm of clock drift. It also heard the Radioberry's test
> tones leak from a dummy load ([results](RB_PLAY.md#results-on-the-real-radio)). Everything else here was tested against a fake SDRplay library
> and synthetic signals. The API part was written from memory. The input names, hardware numbers and LNA limits of the RSP2, RSPdx and RSPdxR2
> were compared with it by the project's coordinator. What must be checked first is under
> [What is unproven](#what-is-unproven) and [First steps](#first-steps-on-the-real-receiver).

It is for HF: `--freq` is 1 kHz to 50 MHz.

## Install

The SDRplay API is proprietary. It is not in this repository, and no script here downloads it or accepts its licence.

1. Download the API version 3 for Linux from the maker's site, read the licence, and install it yourself. It brings the
   header `sdrplay_api.h`, the library `libsdrplay_api` and a service. **The operator must accept the licence, by hand, at a terminal.** The
   installer cannot be driven through a pipe: its licence viewer reads all the input, and nothing is left for the questions after it.
2. Check the service: `systemctl status sdrplay`. Start it if needed: `sudo systemctl start sdrplay`.
3. Build: `make -C tools/sdrplay`. This needs `make` and a C compiler. Without an installed API it stops with a message.
   If the API is not in `/usr/local`: `make -C tools/sdrplay SDRPLAY_INC=/x/include SDRPLAY_LIB=/x/lib`.

Build again after every update of the API: the program refuses to run with a version other than the one it was built for.

**If the build fails with an unknown name, field or type**, a name was remembered wrongly. Correct
`tools/sdrplay/sdrplay_iq.c` from the installed header. Do not add the header to the repository.

## Use

```
tools/rx_record.py --source sdrplay --freq 10000000 --out-dir ~/rec --audio
```

| Option of `rx_record.py` | Meaning |
|---|---|
| `--freq` | The dial frequency: 0 Hz of the audio |
| `--rate` | 48000 (default), 96000 or 192000 |
| `--format` | `cs24_32` (default) or `cs16`; see [Output](#output) |
| `--tuner-offset-hz` | How far from the dial the receiver is tuned. Default 10000. See below |
| `--antenna` | RSP2: `A`, `B`, `HiZ`. RSPdx, RSPdxR2: `A`, `B`, `C`. Default A |
| `--lna-state` | 0 is the most gain. Default 3, a starting point only |
| `--if-gain-reduction` | 20 to 59 dB. Default 40, a starting point only |
| `--serial` | Needed with more than one receiver. Enough of the end of the number will do |

`sdrplay_iq` takes the same options, and also `--buffer-seconds` (1 to 60, default 10) and `--events-fd`. The gain is
fixed: AGC is off. The bias T is switched off.

### Tuner offset

A zero-IF receiver has a false signal (DC spur) at the frequency it is tuned to. So it is tuned beside the wanted band, and the
output is centred on **dial + `--tuner-offset-hz`**. The audio is found at the negative of it:

| `--tuner-offset-hz` | `audio_offset_hz` |
|---|---|
| 10000 (default) | **-10000** |
| -10000 | 10000 |

`audio_offset_hz` = dial frequency - frequency of the I/Q centre: negative means that the dial is below the centre.
**`rx_record.py` takes it from the start message** and writes it to every I/Q sidecar, with or without `--audio`
([RX_RECORD.md](RX_RECORD.md#offset)). Leave `--audio-offset-hz` out. If it is given and differs, the recorder refuses with
exit code 2. Only if you pipe `sdrplay_iq` into `--source stdin` yourself must you give it. The tuner offset
is at least 5 kHz, and at most 15.6 kHz (48 kHz output), 34.8 kHz (96) or 73.2 kHz (192), so that the audio stays in the
flat part of the filter.

### Models

| Model | Support |
|---|---|
| RSP2 | Antennas A, B, HiZ. LNA state 0 to 8; HiZ 0 to 4 |
| RSPdx, RSPdxR2 | Antennas A, B, C. LNA state 0 to 18 up to and including 12 MHz, 0 to 19 above that up to 50 MHz. HDR mode is not used |
| Any other | Common settings only: no choice of antenna, no bias T, notch filters or second tuner. A message says so. The LNA state is not checked here; the API may refuse it |

The frequency that counts for the limit is the tuner's: dial + `--tuner-offset-hz`.

Input names and LNA limits of these three models, and their hardware numbers 2, 4 and 7, were compared by the project's coordinator with
tested station code built on SDRplay's API guide 3.15, section 5. They agree up to 50 MHz. No receiver was used here.

### Privacy

The receive frequency is never printed, nor written to the sidecar: **write it down yourself**. (For the Radioberry the sidecar
has it.) It is visible in the process list. Of the serial number only the last four characters are shown.

## Output

Interleaved I, Q, little-endian, to stdout. Messages go to stderr.

- `cs24_32`: 24-bit values in 32-bit words. 256 steps are one step of the API's 16-bit samples.
- `cs16`: one step is one step of the API's samples.

Filtering to a narrower band removes most of the converter's rounding noise. That is worth 2.7 bits at 48 kHz, 2.2 at 96
and 1.8 at 192 (calculated: half of log2 of the rate ratio). `cs24_32` keeps all of it: 8 more bits, and the filter
calculates with a 24-bit mantissa. `cs16` rounds again and loses it, for half the disk space. On HF with an outdoor
antenna, band noise may hide the difference; that is not measured.

`clipped_samples` in the sidecar only counts samples at the end of the **output** range. The converter can overload long
before that. Use the overload count.

## Losses

The API numbers its samples. A jump in the numbers is a loss, and its size is known. Output sample k belongs to input sample
k × D; an output sample is left out and reported if any of its D input samples was lost, so a loss is rounded outwards, to at
least one output sample. The filter mixes zeros in for the lost samples; that disturbs up to 0.3 ms (15 samples at 48 kHz) on each side.

| What happens | How it is reported |
|---|---|
| Numbers jump forward by up to 10 s | `gap` with its length. `rx_record.py` fills it with zeros |
| The number wraps after 2³² samples (about every 34 minutes) | Nothing: no loss |
| Numbers go back, or jump by more than 10 s | `gap` of unknown length |
| The API reports a stream reset | `reset`, and a `gap` of unknown length unless the numbers simply go on |
| The reader is slower than the buffer | `gap`, cause `output too slow`, with its length |
| Two losses closer together than the filter is long | One gap that covers both |
| Overload | `overload` with `on` true or false. The place is good to some ms |
| The receiver is unplugged, or sends nothing for 5 s | What was received is delivered, then `end` with `ok` false; exit code 1 |

The API's callback only filters and stores in memory. It never waits.

**Loss inside the receiver or the USB driver that does not show in the API's numbers is not seen.** It shows as drift in the sidecar's `clock`.

### Event lines

One JSON object per line, on the descriptor given by `--events-fd` (default: stderr).

```
{"event": "start", "model": "RSPdx", "api": 3.15, "input_rate": 2112000, "rate": 48000, "format": "cs24_32", "audio_offset_hz": -10000, "antenna": "A", "lna_state": 3, "if_gain_reduction_db": 40}
{"event": "gap", "sample": 48000, "length": 1000, "cause": "samples lost before the program"}
{"event": "overload", "sample": 68167, "on": true}
{"event": "reset", "sample": 90000}
{"event": "end", "sample": 144000, "ok": true, "reason": "stopped", "overload_events_lost": 0}
```

`sample` is the position in the output, **with the samples of earlier gaps counted** (a gap of unknown length counts as 0). The
gap's samples are not in the stream. A gap's line is written before the samples that follow the gap, so a reader that looks at
the events after each read of the samples cannot miss one. `length` is `null` if unknown.

In the recorder, gaps are in `gaps` of each sidecar. `source` has `receiver` (the start line), `overloads` and `resets`
(numbers so far) and `events` (the last 100, by position in the run).

Exit codes of `sdrplay_iq`: 0 stopped by a signal, 1 failure, 2 bad arguments. `rx_record.py` completes its files and
exits with 2 if the program fails. Nothing reconnects by itself.

## Filter

The receiver runs at 2112000 samples/s for 48 and 96 kHz, and at 2304000 for 192 kHz: multiples of 192000 just above its
minimum of 2 MS/s. The API can decimate too. **That is not used**: its filters and its effect on the sample numbers
could not be checked without its manual, and the filter here must be good enough in any case.

Measured by `python3 tools/test_sdrplay.py response`, with impulses at every position through the program's own code, and
confirmed with tones:

| Output rate | Audio band, dB | All of ±0.4 × rate, dB | Aliases into the audio band | Into ±0.4 × rate |
|---|---|---|---|---|
| 48000 | -0.0001 to +0.0002 | -0.0002 to +0.0013 | -99.2 dB | -84.7 dB |
| 96000 | +0.0007 to +0.0017 | -0.0000 to +0.0287 | -111.7 dB | -83.9 dB |
| 192000 | +0.0000 to +0.0000 | +0.0000 to +0.0041 | -113.1 dB | -85.7 dB |

Required: 0.1 dB and -80 dB. The audio band is 0 to 3600 Hz at the default offset. Beyond ±0.4 × rate (19.2 kHz at 48 kHz) the
output has aliases and is not flat. **The receiver's analog filter is not in these numbers.** It is set to 200 kHz, or 300 kHz for 192 kHz output.

### Ways compared

`a` marks a repeated moving average: its zeros lie exactly where the aliases come from, so it needs few taps. The last filter
corrects its droop. The others are ordinary low-pass filters; `11,4` means decimation by 11, then by 4. A single number is one filter
for everything. `python3 tools/test_sdrplay.py cost`, best of five runs, whole path with buffer and writer, on an Intel Xeon at
2.1 GHz (a cloud machine), `-O3`, no processor-specific options:

| Output rate | Plan | Input rate | Taps | Million multiplications/s | Processor s per s | Worst alias, dB |
|---|---|---|---|---|---|---|
| 48000 | `44` | 2112000 | 1183 | 113.6 | 0.0443 | -84.7 |
| 48000 | `11,4` | 2112000 | 75 + 109 | 39.3 | 0.0142 | -84.1 |
| 48000 | **`a11,4`** | 2112000 | 51 + 109 | 30.0 | 0.0112 | -84.7 |
| 48000 | `48` | 2304000 | 1289 | 123.7 | 0.0456 | -84.4 |
| 48000 | `8,6` | 2304000 | 51 + 163 | 45.0 | 0.0141 | -84.1 |
| 48000 | `a8,6` | 2304000 | 29 + 163 | 32.4 | 0.0114 | -84.7 |
| 48000 | `a8,3,2` | 2304000 | 29 + 29 + 55 | 27.6 | 0.0104 | -84.5 |
| 48000 | `a16,3` | 2304000 | 91 + 83 | 34.2 | 0.0115 | -85.9 |
| 96000 | `22` | 2112000 | 593 | 113.9 | 0.0425 | -84.6 |
| 96000 | `11,2` | 2112000 | 101 + 55 | 49.3 | 0.0178 | -83.8 |
| 96000 | **`a11,2`** | 2112000 | 71 + 55 | 37.8 | 0.0129 | -83.9 |
| 96000 | `24` | 2304000 | 645 | 123.8 | 0.0461 | -84.7 |
| 96000 | `8,3` | 2304000 | 61 + 83 | 51.1 | 0.0186 | -83.3 |
| 96000 | `a8,3` | 2304000 | 43 + 83 | 40.7 | 0.0151 | -85.8 |
| 192000 | `11` | 2112000 | 297 | 114.0 | 0.0420 | -84.2 |
| 192000 | `12` | 2304000 | 323 | 124.0 | 0.0426 | -84.4 |
| 192000 | `4,3` | 2304000 | 31 + 83 | 67.6 | 0.0249 | -83.6 |
| 192000 | **`a4,3`** | 2304000 | 19 + 83 | 53.8 | 0.0209 | -85.7 |
| 192000 | `a2,6` | 2304000 | 7 + 163 | 78.7 | 0.0233 | -84.2 |
| 192000 | `a2,3,2` | 2304000 | 7 + 29 + 55 | 59.5 | 0.0221 | -84.7 |

Bold is used. All meet the requirements. Runs differ by 10 to 20 %, so close figures are equal. At 48 kHz `a8,3,2` measured 0.0008
cheaper, but needs 9 % more samples from USB, the service and the library. `a11,4` was taken because that work, not measured here, is
assumed to be the larger part.

### The same bits everywhere

On 64-bit ARM the compiler joins a multiplication and an addition into one instruction with one rounding, depending on its options. Then 1 to
1.7 % of the 24-bit values differ by 1 from those of another build (measured on arm64). The Makefile switches that off with
`-ffp-contract=off`: arm64 and x86 then gave the same checksum at all three rates, whatever the other options. It costs no speed. Best of
five runs of the benchmark on a cloud arm64 computer, processor seconds per second of signal; not measured on a Pi:

| Output rate | Joined (`-O3`) | Not joined (used) |
|---|---|---|
| 48 kHz | 0.0146 | 0.0138 |
| 96 kHz | 0.0172 | 0.0161 |
| 192 kHz | 0.0259 | 0.0244 |

## Processor time

Processor seconds per second of signal on the same Xeon. **Not a Raspberry Pi: the Pi 4 figure is still to be measured.**

| Output rate | Filter, buffer, writer (benchmark) | `sdrplay_iq` with the fake library, in real time | `rx_record.py` with `--audio`, `cs24_32` |
|---|---|---|---|
| 48 kHz | 0.011 | 0.023 | 0.036 |
| 96 kHz | 0.013 | 0.025 | 0.039 |
| 192 kHz | 0.021 | 0.035 | 0.047 |

The second column includes the fake library making and pacing its signal; the last two are from one run of 20 s, with start-up. **The real API
library and its service are not in any of these figures.** `sdrplay_iq` prints its own figure when it ends, and the run
report has the recorder's (`cpu_s_per_signal_s`); the service must be read with `top`.

The benchmark needs no API and no receiver, and prints one JSON line:

```
make -C tools/sdrplay bench
tools/sdrplay/build/iq_bench bench 48000
```

## Minimum hardware

For receiving with one SDRplay and recording I/Q and audio. **Decoding is not included**: it runs elsewhere, later.

| Item | Figure | Basis |
|---|---|---|
| Processor, this program and the recorder | 0.06 to 0.08 of one Xeon core | measured, on the Xeon |
| Same on a Pi 4 | 0.2 to 0.4 of one core, of four | assumed: a core 3 to 5 times slower |
| Same on a Pi 3 or Zero 2 W | 0.4 to 0.8 of one core, of four | assumed: a core 6 to 10 times slower |
| SDRplay service and library | unknown | to be measured |
| Memory, `sdrplay_iq` | 14 MB (48 kHz) to 26 MB (192 kHz), of which 9 MB is the fake library's signal | measured with the fake, peak |
| Memory, `rx_record.py` | 37 to 39 MB; up to 46 MB more if the disk stops for 30 s at 192 kHz | measured, peak; the 46 MB calculated |
| Memory, whole machine | 512 MB is enough for the two programs; 1 GB to be safe | assumed: system and SDRplay service not measured |
| USB | One USB 2.0 High Speed (480 Mbit/s) port. The receiver sends 68 Mbit/s, or 74 for 192 kHz output | calculated, at 16 bits each for I and Q |
| Storage, speed | 0.48 MB/s (48 kHz) to 1.63 MB/s (192 kHz), `cs24_32` and audio | calculated |
| Storage, size | 1.7, 3.1 or 5.9 GB per hour at 48, 96, 192 kHz; 42, 75 or 141 GB per day. `cs16`: 1.0, 1.7, 3.1 GB per hour | calculated |
| Storage, kind | Pauses of up to 40 s are bridged by the buffers (30 s and 10 s). A USB SSD is safer than an SD card over many hours | calculated; the advice is assumed |
| Power | The Pi's own supply (Pi 4: 5 V, 3 A). The receiver takes under 0.2 A from USB | from the vendors, from memory; unproven |
| Processor types SDRplay supports on Linux | x86-64, 64-bit ARM (`aarch64`), 32-bit ARMv7 | from the vendor, from memory; check on the download page |

**A Pi smaller than a Pi 4 looks possible, by calculation only.** A Pi 3 has four cores, 1 GB and USB 2.0, and the work here
fits on part of one core. A Zero 2 W is similar with 512 MB, which is tight, and one USB port for everything. On the
Pi 3 the network shares the USB bus, so do not copy files away while recording. The open question is the SDRplay
service. A Pi 1 or the first Zero is out: one slow ARMv6 core. Use a 64-bit system: on 32-bit ARM the compiler does not use the fast
instructions unless told to. Before buying, run the benchmark on the smaller Pi, then the first steps below.

## Checking that the Pi's USB keeps up

1. `lsusb -t`: the receiver must be at `480M`. At `12M` it cannot work: change the cable or the port.
2. `vcgencmd get_throttled` must give `throttled=0x0`. Anything else means a weak supply or heat, and lost samples.
3. Plug the receiver directly into the Pi, without a hub; put the recording disk on the other pair of ports.
4. Record for an hour without looking at anything else, then for an hour with the machine used as it will be. `gap_count` must be 0
   both times, and `dmesg` must have no new USB errors.
5. `drift_ppm` after an hour should be a few ppm and steady. A large negative value is loss that the numbers do not show.

[AGENT_PLAN.md](AGENT_PLAN.md) notes memory fragmentation on a host with the SDRplay driver. Look at `free -m` and `dmesg` before and after long runs.

## What is unproven

The hour on the RSP2 had no gap. So `firstSampleNum` counts input samples one by one at zero IF without decimation, also past the
wrap of its 32 bits after 34 minutes. The Radioberry's tone came out above the set frequency, where it was sent, so the spectrum is not mirrored.
The API accepted the sample rate and filter used in that run; the result does not say which output rate it was.

The compiler finds wrong names, types and fields. It cannot find these, all from memory and not shown by that run:

- The first callback has `reset` set; later ones only after a real reset.
- `Rsp2_AMPORT_1` is the Hi-Z input.
- IF gain reduction of 20 to 59 dB.
- 2112000 and 2304000 samples/s with 200 and 300 kHz filters are both accepted at zero IF.
- Overload messages must be answered, and may be answered from another thread. Event callbacks do not overlap each other.
- `Uninit` may answer "stop pending" and must then be called again.
- Everything here for the RSPdx, the RSPdxR2 and other models. If their audio is missing or upside down, try `--mirrored yes`.
- The service recovers if the program is killed. If the receiver is not found afterwards: `sudo systemctl restart sdrplay`.

## First steps on the real receiver

For the operator, in this order. Write down the results. On the station's Pi 4 the API is installed, the program is built, and one hour was
recorded without a gap (step 12). No result is written down for the other steps.

1. `python3 tools/test_sdrplay.py`: all tests on the machine itself, with the fake library.
2. `tools/sdrplay/build/iq_bench bench 48000` after `make -C tools/sdrplay bench`; also 96000 and 192000. On a Pi 4 these are the missing figures.
3. Install the API and build, as above. Read every compiler message.
4. Connect the receiver and an antenna that carries no transmitter power. Do the first two USB checks above.
5. Run the program alone for ten seconds. Only the start line, the message and `end` should appear, and no `gap`:

   ```
   timeout 10 tools/sdrplay/build/sdrplay_iq --freq 10000000 | wc -c
   ```

   Expect about 3.8 million bytes. If there is a gap for every packet, the sample numbers do not count as assumed.
6. Receive WWV for two minutes, the dial 1 kHz below it, so that the carrier is a 1000 Hz tone:

   ```
   tools/rx_record.py --source sdrplay --freq 9999000 --out-dir ~/rec --file-seconds 30 --seconds 120 \
       --audio --audio-gain-db 40
   ```

   The carrier must be at 1000 Hz in the WAV files. At another place: the offset; missing: `--mirrored yes`, then the antenna.
7. Try each antenna input in use, and see that the right one responds.
8. Set the gain. Lower `--lna-state` and `--if-gain-reduction` until band noise is well above the noise without antenna, and `overloads`
   stays 0 at the busiest time of day. Then set `--audio-gain-db` so that `audio_clipped_samples` is 0.
9. Unplug the receiver while it records. The recorder must complete its files and exit with 2. Plug it in and start again.
10. Stop with Ctrl-C and start again at once, five times: the receiver must be found each time.
11. Look at `top` during a run, for the SDRplay service's share.
12. Do the one-hour USB checks. The sample number wraps after 34 minutes (31 for 192 kHz output): there must be no gap there.
13. Then run for as long as the test will last, before the test.

## Tests

`python3 tools/test_sdrplay.py`, about two minutes. The fake library in `tools/sdrplay/fake` is a **test double** written for these tests, not
SDRplay's code. Except for the long run and the filter, the program runs with the address and undefined-behaviour sanitizers, and once with the thread sanitizer.
