# Continuous receive recorder

`tools/rx_record.py` records I/Q for hours in files of fixed length, and can make 48 kHz upper-sideband
audio in the same pass. It is for on-air tests of a data modem: record now, decode later or on another
machine. **Receive only.**

> **Tested with synthetic signals and a simulated radio only.** It has not run on a Raspberry Pi, a
> Radioberry or any other receiver. See [First steps on the real hardware](#first-steps-on-the-real-hardware).

It needs Linux, Python 3.11 or later and NumPy. Checked with Python 3.11 and NumPy 1.24, the versions of
Raspberry Pi OS Bookworm, on a PC.

## Use

```
SDR-PROGRAM | tools/rx_record.py --source stdin --rate 192000 --format cs16 --out-dir ~/rec
tools/rx_record.py --source radioberry --freq 10000000 --rate 48000 --out-dir ~/rec --audio --audio-gain-db 45
tools/rx_record.py --source sdrplay --freq 10000000 --out-dir ~/rec --audio --audio-offset-hz -10000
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
| `--audio-offset-hz` | Where the audio's 0 Hz (the dial frequency) is, relative to the I/Q centre |
| `--audio-gain-db` | 0 dB: a full-scale I/Q tone gives full-scale audio |
| `--min-free-gb` | Default 2 |
| `--buffer-seconds` | Signal held in memory while the disk is slow, default 30 |

Stop it with Ctrl-C or SIGTERM. The current file is completed and what was already received is kept.

Exit codes: 0 done, input ended or stopped by a signal; 2 bad arguments or the source failed; 3 the radio's
key input is active; 4 packet refused by the transmit check; 5 disk.

**It does not reconnect.** If the radio stops sending for 3 s or the SDR program ends, the recorder completes
its files and exits. Whatever starts it must start it again.

### Mirrored sources

The Radioberry's spectrum is mirrored ([PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md)). The flag corrects the
**audio**. The I/Q files always hold the samples as received, and the sidecar says `mirrored`: when it is
true, use I - jQ. `--audio-offset-hz` is the true direction either way: positive is a higher radio frequency.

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
**Not a Raspberry Pi**; that figure is still to be measured. Every run report has it as `cpu_s_per_signal_s`.

| I/Q rate | `stdin`, `cs16` | with `--audio` | with `--audio-stdout` too | Simulated Radioberry with `--audio` |
|---|---|---|---|---|
| 48 kHz | 0.002 | 0.009 | 0.011 | 0.10 |
| 96 kHz | 0.005 | 0.013 | 0.014 | 0.15 |
| 192 kHz | 0.004 | 0.017 | 0.019 | 0.20 |

The Radioberry costs more because `rb_rx.py` decodes each packet of 126 samples in Python.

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

For the operator, with the Radioberry on the Pi 4. Write down the results; none of this has been done.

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

`python3 tools/test_rx_record.py`, about 40 s. No hardware. They cover sample-exact I/Q and audio across 6 or more boundaries,
injected gaps, a slow disk, a slow and a closed reader, a full disk (simulated), SIGTERM and SIGKILL in the
middle of a file, every input format, the mirrored flag, the filter, and the Radioberry client against a simulated radio.
