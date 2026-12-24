# Progress

## 2026-12-23 — radioberry-1223-0bee

Session scope: first receive on a Radioberry Juice stand-in (Radioberry on a Raspberry Pi 4), characterization, ALE receive.

### What changed

- Add `tools/rb_rx.py`, a receive-only client that refuses to send a key bit, with tests (`tools/test_rb_rx.py`).
- Add `tools/rb_tx_load.py`, short test tones into a dummy load with a separate cutoff process (`tools/test_rb_tx_load.py`).
- Add `tools/rb_sweep.py`, a receive-only 1.8 to 30 MHz sweep.
- Add `docs/CHARACTERIZATION.md` and `docs/PI4_FIRST_RECEIVE.md`: receive, relative transmit levels, two antennas.
- Add `tools/ale/`: runs the MARSCOM APP ALE scanner receive-only on the Radioberry. `build_ale.sh` builds it, `run_ale.sh install` starts the driver, radio program, decoder and scan at boot.
- Fix the ALE decoder's speed in mARScom-link (issue 9, PR 10). One Pi 4 core now decodes one channel in 0.46 of real time (was 1.7).
- Merge PRs 1 to 5 of this repository.

### Verified

- `bash -n tools/ale/{build_ale,load_driver,run_ale}.sh` and `python3 -m py_compile` on the Python tools: exit 0.
- `python3 -m unittest tools/test_rb_rx.py`: 13 tests, OK.
- `python3 -m unittest tools/test_rb_tx_load.py`: 7 tests, OK.
- `python3 tools/ale/test_rb_ale_radio.py` on saga: 3 tests, OK, 1 skipped (end-to-end needs the ALE programs). On the Pi with them: 3 tests, OK.
- On the Pi after a reboot: all four units active, 109 visits a minute, backlog 0. Over 6 hours: 0 restarts, 38 transmissions from 4 stations.

### Next

- First session after loading the driver ignores the gain: issue 6.
- Source of the 30.5 kHz interference: issue 7.
- Untested: boot with no network, `run_ale.sh uninstall`, `rb_sweep.py`: issue 8.
- Nothing has been transmitted with an antenna or amplifier connected. Low-pass filters are needed first (`docs/CHARACTERIZATION.md`).
- The Pi runs the ALE scan all the time. Run `tools/ale/run_ale.sh stop` before other radio use.
