# ALE receive on the Radioberry

Runs the MARSCOM APP scanner (`ale-scan`, `ale-engine`) on the Radioberry. **Receive only.** The ALE
programs are not changed or copied here. They think they are using a receiver tuned by CAT with audio from a
sound card (`--source cat-audio`):

| Part | What it does |
|---|---|
| `rb_ale_radio.py` | `ale-scan` starts it as its CAT helper. Owns the radio through `tools/rb_rx.py`, tunes it, makes 48 kHz upper-sideband audio |
| `arecord` | `ale-scan` starts it in place of the real `arecord`. Copies that audio from a socket |
| `radioberry.json` | Radio gain, audio gain and the measured tuning times |
| `run_ale.sh` | `start`, `stop` or `status` for the radio program, engine and scanner as systemd units |

## Set up

1. Build `ale-scan` and `ale-engine` on the Pi from `greybeard-ale` commit `7fe0adc`, with no radio
   drivers. Put them in `~/ale/kz`, or set `ALE_BIN`.
2. Make the channel plan from that checkout and copy it to `~/ale/hfn-amateur`, or set `ALE_PLAN`:
   `python3 tools/merge_plan.py --plan amateur plans/amateur/hfn-rtlsdr -o hfn-amateur --audio-receiver`
3. Load the radio driver (see `docs/PI4_FIRST_RECEIVE.md`), then run `tools/ale/run_ale.sh start`.

Decoded words go to `~/ale/log/words.jsonl`. The units do not survive a reboot.

## Checks, 2026-12-23

- `test_rb_ale_radio.py`, 3 tests, on the Pi: a fake radio sends ALE on one channel only. The real
  `ale-scan` decodes it on that channel and the helper never sets the transmit bit.
- `measure_tune.py`, against WWV on 10 MHz, 50 retunes: old audio lasts 12 ms (median) and 17.4 ms at most
  after a tune. `radioberry.json` allows 25 ms.
- Scan on the antenna: nine channels, 2 a second.
