# Continuous receive recorder

`tools/rx_record.py` records I/Q for hours in files of fixed length, and can make 48 kHz upper-sideband
audio in the same pass. It is for on-air tests of a data modem: record now, decode later or on another
machine. **Receive only.**

> **It has recorded for 3,660 s from an SDRplay RSP2 on the station's Pi 4**, 2026-12-24, I/Q and audio, while the player sent to a
> simulated radio on the same Pi: 0 gaps, 0 overloads, 0 clipped samples, 7 files, 2.8 ppm of clock drift. With the Radioberry as its source
> it was tested against a simulated radio only. See [First steps on the real hardware](#first-steps-on-the-real-hardware).

It needs Linux, Python 3.11 or later and NumPy. Checked with Python 3.11 and NumPy 1.24, the versions of
Raspberry Pi OS Bookworm, on a PC. All tests of `tools/` also passed on the station's Pi 4.

## Use

```
SDR-PROGRAM | tools/rx_record.py --source stdin --rate 192000 --format cs16 --out-dir ~/rec
tools/rx_record.py --source radioberry --freq 10000000 --rate 48000 --out-dir ~/rec --audio --audio-gain-db 45
tools/rx_record.py --source sdrplay --freq 10000000 --out-dir ~/rec --audio
tools/rx_record.py --source synthetic --seconds 30 --out-dir ~/rec --audio
```

| Option | Meaning |
|---|---|
| `--source` | `stdin`, `radioberry`, `sdrplay` ([SDRPLAY.md](SDRPLAY.md)), or `synthetic` (a tone, to try the rest without a radio) |
| `--rate` | I/Q samples per second. Audio needs a multiple of 48000. Radioberry: 48000, 96000, 192000 or 384000 |
| `--format` | For `stdin`; see [formats](#iq-files) |
| `--freq`, `--gain`, `--port` | Radioberry, as in `rb_rx.py`. `--freq` also for the SDRplay |
| `--serial`, `--tuner-offset-hz`, `--antenna`, `--lna-state`, `--if-gain-reduction` | SDRplay only: [SDRPLAY.md](SDRPLAY.md) |
| `--mirrored` | `auto` (default: yes for the Radioberry, no for the others), `yes` or `no` |
| `--out-dir`, `--name` | An existing directory, and the start of the file names |
| `--file-seconds` | Length of each file, default 600, at most 3600 |
| `--seconds` | Stop after this much signal. Default: run until stopped |
| `--audio` | Also write WAV files |
| `--audio-stdout` | Also send the audio to stdout |
| `--audio-offset-hz` | Where the wanted dial frequency (the audio's 0 Hz) is, relative to the I/Q centre. Written to the sidecars, also without `--audio`. Default: 0, but see [offset](#offset) for `stdin` and `sdrplay` |
| `--audio-gain-db` | 0 dB: a full-scale I/Q tone gives full-scale audio |
| `--min-free-gb` | Default 2 |
| `--buffer-seconds` | Signal held in memory while the disk is slow, default 30 |
| `--benchmark` | With `synthetic` only: measure this machine; see [Minimum hardware](#minimum-hardware) |

Stop it with Ctrl-C or SIGTERM. The current file is completed and what was already received is kept.

Exit codes: 0 done, input ended or stopped by a signal; 2 bad arguments or the source failed; 3 the radio's
key input is active; 4 packet refused by the transmit check; 5 disk.

**It does not reconnect.** If the radio stops sending for 3 s or the SDR program ends, the recorder completes
its files and exits. Whatever starts it must start it again.

### Mirrored sources

The Radioberry's spectrum is mirrored ([PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md)). The flag corrects the
**audio**. The I/Q files always hold the samples as received, and the sidecar says `mirrored`: when it is
true, use I - jQ. `--audio-offset-hz` is the true direction either way: positive is a higher radio frequency.

### Offset

`audio_offset_hz` = wanted dial frequency - frequency of the I/Q centre, in Hz. **Negative: the dial is below the centre.** The
direction is the true one, after I - jQ if `mirrored` is true.

| Source | Without `--audio-offset-hz` |
|---|---|
| `radioberry`, `synthetic` | 0: the dial is the centre |
| `sdrplay` | The value from the receiver program's start message, -10000 by default. If the option is given and differs, the recorder refuses to run |
| `stdin` | `null` in the sidecar: not known. `--audio` then assumes 0, with a warning. **Give the option if you know the value**, 0 included |

### Live audio

```
tools/rx_record.py ... --audio-stdout | DECODER
tools/rx_record.py ... --audio-stdout | ssh HOST DECODER
```

Raw signed 16-bit little-endian, 48 kHz, mono, no header. It is about 0.15 s behind the source. If the reader
is slow, up to 2 s waits in memory; after that whole blocks of 75 ms are dropped for the reader. **The stream
does not mark the drop**: the reader sees a jump. If the reader closes, the recording goes on. Dropped samples
are counted in the log and the run report. The files are never affected.

## Files

```
rx-20261223T120000Z-00000.cs16          I/Q, no header
rx-20261223T120000Z-00000.cs16.json     its sidecar
rx-20261223T120000Z-00000.wav           audio, with --audio
rx-20261223T120000Z-00000.wav.json
rx-20261223T120000Z-run.json            report on the whole run, written at the end
```

The time in the name is the start of the run. The number counts files. Files join without a lost or repeated
sample. I/Q file N and WAV file N cover the same time.

A file is written as `NAME.part`, forced to disk and renamed. Its sidecar comes last, so **a file is complete
when its `.json` exists**. After a power cut only the current files are left as `.part`. The I/Q one can still
be read as raw samples; the WAV header gives the full length, not the true one. No recording is ever deleted or overwritten.

### I/Q files

Interleaved I, Q, in the format in which the source gave them.

| Format | Sample | Bytes per I/Q pair |
|---|---|---|
| `cu8`, `cs8` | 8-bit unsigned (RTL-SDR), 8-bit signed | 2 |
| `cs16` | 16-bit | 4 |
| `cs24_32` | 24-bit value in a 32-bit word: the Radioberry, same as `rb_rx.py` | 8 |
| `cs32` | 32-bit | 8 |
| `cf32` | 32-bit float, full scale 1.0 | 8 |

### Sidecar

| Field | Meaning |
|---|---|
| `start_utc` | Time of the first sample by the system clock, from the moment its block arrived. Delay in the radio and in the SDR program is not known and not removed |
| `first_sample` | Position of the file's first sample in the run. The next file starts at `first_sample + samples` |
| `rate`, `samples`, `format`, `mirrored` | |
| `audio_offset_hz` | Where the wanted dial frequency is in the I/Q: [offset](#offset). `null`: not known. In a WAV sidecar `offset_hz` is the value the audio was made with |
| `sha256` | Of the whole file, so `sha256sum` gives the same value |
| `clipped_samples` | I/Q pairs with I or Q at the end of the format's range. A radio with fewer bits than its format can clip without reaching it |
| `gaps` | `sample` (in the run), `file_sample` (in this file), `length` in samples, `zero_filled`, `cause`. The first 1000; `gap_count` is the full number |
| `clock` | See below |
| `source` | For the Radioberry this includes the receive frequency. Check before you publish a sidecar |

WAV sidecars use audio samples. Audio sample k is at I/Q sample k × rate / 48000: the filter delay is removed.

### Gaps

- A gap of known length is **filled with zeros**, so sample position stays proportional to time. The filter
  spreads its effect in the audio by 12.5 ms each way.
- A gap of unknown length, or longer than 60 s, is reported but not filled (`zero_filled` false).
- Radioberry: gaps come from packet numbers. The Pi's host program makes those numbers itself, so samples
  lost before it **do not show as a gap**. They show as drift.
- `stdin`: a pipe carries no information about loss. **Loss inside the SDR program shows only in its own
  messages and as drift.** If the disk stops for longer than the buffer, the recorder makes the pipe wait, and
  `input_held_back_s` in the run report is above 0. A live SDR program may have lost samples at that time.
- SDRplay: gaps come from the API's sample numbers and from the program's own buffer: [SDRPLAY.md](SDRPLAY.md#losses).
- Radioberry with the disk stopped for longer than the buffer: the samples are dropped and reported as a gap,
  cause `recorder too slow`.

### Clock

`synchronised` is the kernel's flag, which every NTP program sets. It is read at the end of each file. The Pi
has no clock of its own: without a network, start times can be far off, and the log has a warning.

`drift_s` and `drift_ppm` compare the sample count with the system clock, starting 5 s into the run. Positive:
more samples than the clock calls for. `clock_steps_s` is how far the clock was set in that time, and is not in
the drift. Blocks arrive with some ms of jitter, so allow an hour for a figure good to a few ppm. Steady loss makes the
drift negative; a single jump in it is a lost piece. The log has a line every 60 s.

## Audio passband

One linear-phase filter, **flat from 200 to 3400 Hz**, wider than the 300 to 3000 Hz required. A
MIL-STD-188-110 serial-tone signal is centred on 1800 Hz at 2400 baud: its Nyquist band is 600 to 3000 Hz and
its skirts go beyond, so the filter keeps clear of 3000 Hz. The price is that signals up to 3400 Hz above the
dial come through.

Measured with tones from complex I/Q to 16-bit audio, `python3 tools/test_rx_record.py response`:

| Audio, Hz | Level, dB |
|---|---|
| 50 | -22.25 |
| 100 | -6.02 |
| 200, 300, 600, 1000, 1800, 2400, 2700, 3000, 3200, 3400 | 0.00 |
| 3500 | -6.02 |
| 3600 | -78.0 |

| Item | Result |
|---|---|
| Ripple, 300 to 3000 Hz, every 25 Hz | -0.0002 to +0.0004 dB (limit: 0.5 dB) |
| Lower sideband, 0 to -3600 Hz | -75 dB or better |
| 3600 to 12000 Hz | -78 dB or better |

The numbers are the same at 48, 96 and 192 kHz, with offsets of 0, -20 and +50 kHz. **This is the
recorder's filter only.** The receiver's own filter comes before it and has not been measured: keep the audio
band well inside the I/Q band.

## Disk use

GB (10⁹ bytes) per hour:

| I/Q rate | `cs16` | `cs24_32` (Radioberry), `cf32` |
|---|---|---|
| 48 kHz | 0.69 | 1.38 |
| 96 kHz | 1.38 | 2.76 |
| 192 kHz | 2.76 | 5.53 |

Audio adds 0.35 GB per hour. The log gives the hours of room at the start. Free space is checked before the
start and every second; below `--min-free-gb` the recorder completes its files and exits with code 5.

## Processor time

Processor seconds per second of signal, all threads, on an Intel Xeon at 2.1 GHz (a cloud machine), Python 3.11, NumPy 1.24.
**Not a Raspberry Pi.** On the station's Pi 4 only this was measured: 0.016 with a synthetic source, and 47 MB with a full 30 s buffer. Every run report has it as `cpu_s_per_signal_s`.

| I/Q rate | `stdin`, `cs16` | with `--audio` | with `--audio-stdout` too | Simulated Radioberry with `--audio` |
|---|---|---|---|---|
| 48 kHz | 0.002 | 0.009 | 0.011 | 0.10 |
| 96 kHz | 0.005 | 0.013 | 0.014 | 0.15 |
| 192 kHz | 0.004 | 0.017 | 0.019 | 0.20 |

The Radioberry costs more because `rb_rx.py` decodes each packet of 126 samples in Python.

## Minimum hardware

For a machine that **only records**; decoding is done later on another one. **Only two figures here come from a
Raspberry Pi**, and say so. Each is marked:

- **M**, measured with a synthetic signal on a cloud PC: Intel Xeon at 2.1 GHz, Python 3.13, NumPy 2.5, ext4 on
  a virtual disk. Memory and processor time will differ on a Pi.
- **C**, calculated from the sample size and rate.
- **A**, assumed, to be checked.

**The cheapest setting that is enough for a 3 kHz signal decoded later is 48 kHz I/Q without `--audio`**: `cs16`
from an SDR program, `cs24_32` from the Radioberry. The band is 48 kHz wide, and the audio can be made from the
I/Q afterwards, [bit for bit the same](#decoding-on-another-machine) (M). 96 and 192 kHz add nothing for one 3 kHz signal.

| Item | Enough for that setting | |
|---|---|---|
| Processor, `stdin` | 0.005 s per second of signal on the PC; 0.016 on the real Pi 4, with a synthetic source. The SDR program comes on top | M; M on the Pi |
| Processor, Radioberry | 0.08 on the PC with a simulated radio; about 0.4 on a Pi 4. The radio's host program comes on top | M; A |
| Memory | 38 MB, or 50 MB with the 30 s buffer full (47 MB on the real Pi 4), plus the system. A 1 GB machine is ample | M; A |
| Storage speed | 0.19 MB/s (`cs16`) or 0.38 MB/s (`cs24_32`), **with no pause over 30 s**. Any card marked Class 10 (10 MB/s) has the speed; its pauses are not known | M; A |
| Storage size | 0.69 or 1.38 GB per hour. For 100 hours: 69 GB, so a 128 GB card, or 138 GB, so 256 GB | C |
| Network | None to record. To copy files away as they are made: 1.5 or 3.1 Mbit/s, any Ethernet or Wi-Fi link | C; A |
| Clock | NTP, synchronised before the start and all through. A Pi 4 has no clock that runs without power. Decoding does not need it; knowing when a signal was sent does | A |

The recorder stops when less than `--min-free-gb` (2 GB) is free, so add that and the system's own files to the size.

### Measured at each setting

`--benchmark`, two runs of each, the higher value shown. M for all, on the PC.

| I/Q rate | Audio | Processor s per signal s, `cs16` / `cs24_32` | Peak memory, MB | with full buffer, MB | Disk write, MB/s |
|---|---|---|---|---|---|
| 48 kHz | no | 0.005 / 0.005 | 38 / 39 | 44 / 50 | 0.19 / 0.38 |
| 48 kHz | yes | 0.015 / 0.016 | 39 / 39 | 45 / 51 | 0.29 / 0.48 |
| 96 kHz | no | 0.005 / 0.006 | 38 / 39 | 50 / 62 | 0.38 / 0.77 |
| 96 kHz | yes | 0.018 / 0.021 | 40 / 41 | 51 / 64 | 0.48 / 0.86 |
| 192 kHz | no | 0.006 / 0.007 | 39 / 41 | 62 / 87 | 0.77 / 1.54 |
| 192 kHz | yes | 0.027 / 0.028 | 42 / 44 | 66 / 91 | 0.86 / 1.63 |

**The longest disk stall that loses nothing is 30.0 s at every setting**: it is the buffer, not the rate, that sets it.
In a separate check at 192 kHz a stall of 30.0 s lost nothing and one of 30.3 s lost one block. A longer
buffer costs little: 120 s at 48 kHz is 23 MB (`cs16`) or 46 MB (`cs24_32`) (C). A second stall before
the backlog is written has less room.

Ten minutes in real time at the largest setting (192 kHz `cs24_32` with audio, 60 s files) gave the same figures: 0.028,
44 MB, no gaps, never more than one block waiting (M).

The Radioberry client against a simulated radio, 20 s runs: 0.08, 0.12 and 0.17 at 48, 96 and 192 kHz, and 0.09, 0.12
and 0.19 with `--audio`. **`--benchmark` does not include this cost**, which is far larger than the recorder's own.

### Card wear

| 100 hours of | Written, GB (C) | Full writes of a 128 GB card (C) |
|---|---|---|
| 48 kHz `cs16`, the cheapest | 69 | 0.5 |
| 48 kHz `cs24_32`, Radioberry | 138 | 1.1 |
| 192 kHz `cs24_32` with audio, the most | 588 | 4.6 |

The file system added 1 to 3 % to what reached the disk (M, 30 s runs on ext4). Assume a plain card lasts 500 full writes
(A): the cheapest setting then uses about 0.1 % of it per 100 hours, the largest about 1 %. What the card
adds inside is not known; at ten times as much it is still only 10 %. Wear is not the limit. A sudden power cut is the larger
risk to a card, and a USB SSD is the safer choice for long tests (A).

### Smaller than a Pi 4

Assumed speed of one core: the PC is 5 times a Pi 4, 10 times a Pi 3 and 20 times a Zero 2 W. Published single-core
results put the [Pi 3 B+ at about 1.4 times slower than a Pi 4](https://sbc.compare/raspberry-pi-3-model-b-plus/raspberry-pi-4)
and the [Zero 2 W at 2](https://sbc.compare/raspberry-pi-4/raspberry-pi-zero-2-w) to
[4 times slower](https://browser.geekbench.com/v6/cpu/compare/265980?baseline=4620141).

| Processor s per signal s at 48 kHz, no audio (A) | Pi 4 | Pi 3 | Zero 2 W |
|---|---|---|---|
| `stdin` | 0.03 | 0.05 | 0.1 |
| Radioberry client | 0.4 | 0.8 | 1.6 |

- **Recording `stdin`: a Pi 3 or a Zero 2 W looks possible.** Memory is enough on both (1 GB, 512 MB). What
  decides it is the SDR program on the same machine: its processor time, its USB load, and whether it exists for that board.
- **Recording the Radioberry: doubtful on a Pi 3, unlikely on a Zero 2 W** as `rb_rx.py` is now. It decodes 381 packets a
  second in Python, on one core. On a Pi 4 that client alone has already run for 10 minutes at 48 kHz without a gap
  ([PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md)); the recorder has not. Whether the radio's host program and driver run on the
  smaller boards has not been checked.

Two results decide it: `--benchmark` on the board, then `cpu_s_per_signal_s`, gaps and drift in the run report of an hour
with the real source. Below 0.5 is comfortable, near 1 is too much (A).

### Benchmark

```
tools/rx_record.py --source synthetic --benchmark --rate 48000 --format cs24_32 --out-dir ~/rec 2>/dev/null
```

It opens no radio. Give it a directory on the disk that will be used. It records `--seconds` of signal (default
20) in real time, then again with a disk that stops until a block is lost: about a minute in all. It prints one
JSON line and deletes its files. `--rate`, `--audio`, `--file-seconds` and `--buffer-seconds` work as usual;
here `--format` picks the sample size.

| Field | Meaning |
|---|---|
| `result` | `done`, or why it stopped; then figures are missing |
| `cpu_s_per_signal_s` | All threads, normal recording |
| `peak_memory_mb`, `peak_memory_full_buffer_mb` | Of the process, in normal recording and after the stall |
| `disk_write_mb_per_s` | What the setting needs, from the file sizes. Not what the disk can do |
| `most_waiting_s` | The most signal that waited in memory in normal recording. 0.05 is one block: no wait |
| `longest_stall_s` | From the moment the disk stopped until the first block was lost |
| `catch_up_s` | Time to write that backlog and force it to disk |

For a real card, look at `most_waiting_s` over a long run: `--seconds 3600`. It must stay far below `longest_stall_s`.

### Decoding on another machine

Copy each **I/Q file and its sidecar**: `NAME-00000.cs16` and `NAME-00000.cs16.json` (or `.cs24_32`). Nothing else is needed.
Only a file that has its `.json` is complete. The fields to use:

| Field | Needed for |
|---|---|
| `format`, `rate` | Reading the samples. [Formats](#iq-files) |
| `mirrored` | When true, use I - jQ |
| `audio_offset_hz` | Where the wanted dial frequency is: that many Hz above the I/Q centre, below it if negative. [Offset](#offset) |
| `gaps`, `gap_count` | Where samples are missing, and whether zeros stand in their place |
| `first_sample`, `samples` | Joining files: the next one starts at the sum. A signal may cross the boundary |
| `sha256` | Checking the copy |
| `start_utc`, `clock.synchronised` | The time of a signal; not for decoding itself |
| `source.freq_hz` | Radioberry only: the frequency of the I/Q centre |

To get the audio band by other means: take I - jQ if `mirrored`, then multiply sample n by exp(-2πi × `audio_offset_hz` × n / `rate`).
The dial frequency is then at 0 Hz, and an upper-sideband signal lies between 0 and +3600 Hz.

**If `audio_offset_hz` is `null`** (`stdin` without the option), or is missing (files made before the field existed), the sidecar does
not say where the signal is. The operator must send the value along; do not assume 0.

This makes the audio on the other machine, much faster than real time, from one or more files in order. It writes a
second copy of the I/Q, and its start times are those of the conversion. Take the values from the sidecar; these
are those of an SDRplay recording with default settings:

```
cat rx-20261223T120000Z-*.cs24_32 | tools/rx_record.py --source stdin --rate 48000 --format cs24_32 \
    --mirrored no --audio-offset-hz -10000 --audio --out-dir ~/decode
```

With the same `--audio-gain-db` the result is bit for bit the audio made while recording.

With `--audio` at recording time a **`.wav` alone** is enough for a decoder that takes 48 kHz mono audio: its header has rate and
length. Its sidecar then adds only gaps, time and checksum.

## Using rsp2-record as a source

`rsp2-record` ([mARScom-station](https://github.com/Alex-Pennington/mARScom-station), read at `03fbff1`) writes
`NAME.cs16`, interleaved 16-bit I, Q, which is `--format cs16` here. It cannot be piped in as it is:

| Now | Needed |
|---|---|
| Writes only to a new file in `--out-dir`; refuses a name that exists, so a named pipe does not work either | Samples to stdout, messages only to stderr |
| `--seconds` is required, at most 600 | No limit |
| 2 to 10 MS/s | A filter and decimation to 48, 96 or 192 kHz. At 2 MS/s an hour is 28.8 GB, and 2000000 is not a multiple of 48000, so there is no audio. 2304000 is (48 ×), but is 33 GB an hour |
| Fills lost samples with zeros, and gives only the totals (`lost_samples`, `unsized_gaps`) in its sidecar at the end | Position and length of each loss while it runs, and a way for this recorder to read them. Until then its losses are in the file as zeros and are **not** in `gaps` |
| Tunes to dial + `--offset-hz` (default +10000) | Nothing: use `--audio-offset-hz -10000` here |

None of this is written for `rsp2-record`. **For an SDRplay receiver use `--source sdrplay`** ([SDRPLAY.md](SDRPLAY.md)), which
has its own program.

To add a source of another kind, write a class like `Stdin` in `rx_record.py`; the comment above it gives the interface.

## First steps on the real hardware

For the operator, with the Radioberry on the Pi 4 as the source. Write down the results. The tests of step 1 have passed on the station's Pi;
no result is written down for the other steps. For the SDRplay see [SDRPLAY.md](SDRPLAY.md#first-steps-on-the-real-receiver).

1. Run the tests on the Pi: `python3 tools/test_rx_record.py`.
2. Free the radio: `tools/ale/run_ale.sh stop`.
3. Check the clock: `timedatectl` must say `System clock synchronized: yes`.
4. Allow a larger network buffer, or short delays can lose packets: `sudo sysctl -w net.core.rmem_max=4194304`.
   This lasts until the next boot.
5. Receive WWV for two minutes, the dial 1 kHz below it, so that the carrier is a 1000 Hz tone:

   ```
   tools/rx_record.py --source radioberry --freq 9999000 --out-dir ~/rec --file-seconds 30 --seconds 120 \
       --audio --audio-gain-db 45
   ```

   Expect 4 files of each kind, no gaps and no clipping. In the WAV files the carrier must be at 1000 Hz. If it
   is missing, check `--mirrored` first. Adjust `--audio-gain-db` until noise is well above one step and
   `audio_clipped_samples` is 0. 45 dB is only the value the ALE scan uses.
6. Read `cpu_s_per_signal_s` in the run report. That is the missing Pi figure. Near 1 is too much: the client is mostly
   one Python process on one core. Try 48 kHz first, then 96 and 192 kHz.
7. Record for an hour to the disk that will be used. Check gaps, `drift_ppm`, and `waiting` in the log: it shows how far
   the disk falls behind. An SD card may be too slow at a file boundary.
8. Then run for as long as the test will last, before the test. Use `nohup`, `tmux` or a systemd unit, so
   that a closed terminal does not stop it.
9. `run_ale.sh start` when done.

## Tests

`python3 tools/test_rx_record.py`, about 50 s. No hardware. They cover sample-exact I/Q and audio across 6 or more boundaries,
injected gaps, a slow disk, a slow and a closed reader, a full disk (simulated), SIGTERM and SIGKILL in the
middle of a file, every input format, the mirrored flag, the offset, the filter, and the Radioberry client against a simulated radio.
