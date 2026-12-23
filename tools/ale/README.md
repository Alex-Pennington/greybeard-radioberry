# ALE receive on the Radioberry

Runs the MARSCOM APP scanner (`ale-scan`, `ale-engine`) on the Radioberry. **Receive only.** The ALE
programs are not copied here. They think they are using a receiver tuned by CAT with audio from a
sound card (`--source cat-audio`):

| Part | What it does |
|---|---|
| `rb_ale_radio.py` | `ale-scan` starts it as its CAT helper. Owns the radio through `tools/rb_rx.py`, tunes it, makes 48 kHz upper-sideband audio |
| `arecord` | `ale-scan` starts it in place of the real `arecord`. Copies that audio from a socket |
| `radioberry.json` | Radio gain, audio gain and the measured tuning times |
| `build_ale.sh` | Builds `ale-scan` and `ale-engine` on the Pi |
| `run_ale.sh` | `install`, `start`, `stop`, `status` or `uninstall`. Installed units start at boot |
| `load_driver.sh` | Loads the radio driver at boot |

## Set up

1. On another computer, with a checkout of `greybeard-ale` at `7fe0adc` and one of `mARScom-link` main:
   `tools/ale/build_ale.sh GREYBEARD_ALE_DIR MARSCOM_LINK_DIR USER@PI`
2. Make the channel plan from the `greybeard-ale` checkout and copy it to `~/ale/hfn-amateur` on the Pi:
   `python3 tools/merge_plan.py --plan amateur plans/amateur/hfn-rtlsdr -o hfn-amateur --audio-receiver`
3. Copy `tools/` to the Pi. There, with the radio driver built (see `docs/PI4_FIRST_RECEIVE.md`), run
   `tools/ale/run_ale.sh install`.

Decoded words go to `~/ale/log/words.jsonl`; `run_ale.sh status` lists the last transmissions heard. **Run
`run_ale.sh stop` before using the radio for anything else**, then `start`. A stop lasts until the next boot.

The Pi has no clock of its own. The scan waits up to 2 minutes for network time at boot, because it takes the time
once, at its start.

## Checks, 2026-12-23

- `test_rb_ale_radio.py`, 3 tests, on the Pi: a fake radio sends ALE on one channel only. The real
  `ale-scan` decodes it on that channel and the helper never sets the transmit bit.
- `measure_tune.py`, against WWV on 10 MHz, 50 retunes: old audio lasts 12 ms (median) and 17.4 ms at most
  after a tune. `radioberry.json` allows 25 ms.
- Scan on the antenna, one engine with the speed fix: 103 to 121 visits a minute over 13 minutes, against 120 at
  2 channels a second, with no backlog. Three stations heard between 12:16 and 14:12 UTC, on 3.6, 7.1, 10.1 and
  18.1 MHz.
- After a reboot the driver, radio program, decoder and scan start without help.

## Decoder speed

Before [mARScom-link PR 10](https://github.com/Alex-Pennington/mARScom-link/pull/10) one Pi 4 core took 1.7 times
real time for one channel. The scan fell behind after about 10 minutes and dropped to 11 visits a minute. With it, 39 s
of audio takes 18 s. `build_ale.sh` refuses a `mARScom-link` checkout without it.
