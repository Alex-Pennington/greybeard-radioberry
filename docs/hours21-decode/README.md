# 21 recorded hours: decode report

Decoded 2026-12-29 on Munin (x86_64, 8 cores, 31 GiB; Ubuntu 24.04). Recordings: NAS share "temp", `offline-decoder\incoming`, 21 `hours-*` folders, copied read-only (`tools/copy.sh`, `copy.log`).
Evidence: this folder, from `/scratch/hours21` on Munin (text files only; `MODE.bin` copies, `got.bin` and the recordings are not here). `incoming/...` paths name files of the hour folders on the NAS. Other paths are relative to this folder.

## Answer

**The bench does not give zero bit errors in every hour. 16 of 21 modes pass, 5 fail: 75L, 600S, 1200S, C3200M, C3200L.**
No mode had a wrong bit. Each failure is a receiver that stopped delivering data before the end (`work/MODE/rxN/got.bin` is an exact prefix of `MODE.bin`). Four of the five
failures lie at a 40 to 68 ms loss of the RF signal in the recording. A fifth loss of the same kind (600L) did not stop the 600L receiver. The cause of the losses is not known.

## Builds and tools

| Item | Value | Source |
|---|---|---|
| Modem build (BUNDLE) | mARScom-modem 7277795f3b98a300d80f2be224141048cc38aed0, named by the mARScom lead (`tyr-marscom-orchestrator-1228-1336`), no option or macro set | `bundle/modem_commit.txt`, `build.log` |
| Bundle | steps of greybeard-pi-cluster 19fd35c8 `receiver-timing/build.sh`, static, g++ 13.3.0, NumPy 2.1.3 wheel (SHA-256 2312b2aa...541b); base.zip SHA-256 69996bf93659ed3a56d760a82fb093c81ece558509ce2ab075d08a284ec339dc | `tools/build_bundle.sh`, `build/base-pins.json`, `bundle-sha256.txt` |
| Change to the pi-cluster clone | `receiver-timing/modem_commit.txt` set to 7277795 in the local clone only, so the bundle names the build it holds. Not committed | `git -C pi-cluster diff` |
| Build that made the signals | 60b761e02412290ef3103170ef14234890f1d859 | `modem_commit` in each `hour.json` |
| Decode tool | greybeard-radioberry `tools/hours_decode.py`, clone at 76dccac; the file is the same at 4902a4d | `git diff 4902a4d 76dccac -- tools/hours_decode.py` (empty) |
| Computer | Munin | `metaN.json` `host` |

## Checks before the decode (procedure 2 and 3)

- The signal set was not made again. Each hour folder holds its `MODE.bin` and `hour.json`. In all 21, `MODE.bin` matches `hour.json` `payload_sha256`, and every file matches `MANIFEST.sha256` and its sidecar SHA-256 (`work/MODE/prep.json`; `tools/prep_hour.py`).
- Audio joined in file order, samples copied unchanged, contiguous by `first_sample` + `samples` (`prep.json` `problems` empty for all 21). No filter, no resample.
- 600L and 1200S recorder summaries are in their folders: `rx-20261224T211121Z-run.json`, `rx-20261224T221934Z-run.json`.

## Results

One row per mode, from the valid try. Result column lists every try. Sources: `work/MODE/resultN.txt`, `metaN.json` (tool output); `incoming/hours-*-MODE/rx-*-run.json` (Rec s, gaps, overloads, clipped, drift at end of hour);
last `drift` line of `recorder.log`; `rxN/lan/modem.log` (serial receiver only: frequency offset `foff`, level over the noise before the preamble); `work/MODE/dropouts1ms.json`.
SNR in 3 kHz: **not known** (no tool gives it). Appendix C receiver writes no log: its offset and level are **not known**. "Rx MiB / CPU s / Wall s" are from `hours_decode.py`.

| Mode | Found | Bursts | EOM | Bits rx | Wrong | Missing | Extra | Slip | Result (tries) | Rx MiB | Rx CPU s | Wall s | Rec s | Gaps | Overloads | Clipped I/Q | Clipped audio | Drift ppm, run report | Drift ppm, last log line | Rx freq offset Hz | Rx level over noise dB | Dropouts (1 ms scan) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 75S | 75S | 1 | True | 270000 | 0 | 0 | 0 | none | PASS (1:fail OOM-killed, invalid, 2:fail OOM-killed, invalid, 3:pass) | 7322 | 330 | 261 | 3678.039 | 0 | 0 | 0 | 0 | 4.43 | 2.31 | +9.43 | 53.1 | 0 |
| 75L | not known | not known | not known | not known | not known | not known | not known | none | FAIL (1:fail OOM-killed, invalid, 2:fail OOM-killed, invalid, 3:fail, 4:fail) | not known | not known | not known | 3684.637 | 0 | 0 | 0 | 0 | -0.75 | -5.12 | +9.24 | 53.0 | 3000.157 s/6 ms, 3000.164 s/1 ms, 3000.167 s/1 ms, 3000.169 s/47 ms, 3005.822 s/5 ms |
| 150S | 150S | 1 | True | 540000 | 0 | 0 | 0 | none | PASS (1:fail OOM-killed, invalid, 2:fail OOM-killed, invalid, 3:pass) | 3808 | 346 | 277 | 3678.1 | 0 | 0 | 0 | 0 | -2.5 | -7.9 | +9.27 | 53.2 | 372.52 s/2 ms |
| 150L | 150L | 1 | True | 540000 | 0 | 0 | 0 | none | PASS (1:pass) | 1340 | 969 | 895 | 3684.036 | 0 | 0 | 0 | 0 | -10.68 | -7.97 | +9.30 | 53.4 | 0 |
| 300S | 300S | 1 | True | 1080000 | 0 | 0 | 0 | none | PASS (1:pass) | 3812 | 356 | 280 | 3676.023 | 0 | 0 | 0 | 0 | -0.75 | -14.94 | +9.22 | 53.1 | 0 |
| 300L | 300L | 1 | True | 1080000 | 0 | 0 | 0 | none | PASS (1:pass) | 1342 | 959 | 882 | 3684.881 | 0 | 0 | 0 | 0 | -4.84 | 0.15 | +9.14 | 53.0 | 0 |
| 600S | 600S | 1 | True | 735480 | 0 | 1424520 | 0 | {"offset_bits": 0, "ber_at_offset": 0.0} | FAIL (1:fail, 2:fail, 3:fail, 4:fail) | 3738 | 344 | 269 | 3676.443 | 0 | 0 | 0 | 0 | -0.2 | -4.87 | +9.26 | 52.7 | 1295.998 s/6 ms, 1296.008 s/65 ms, 1597.962 s/9 ms |
| 600L | 600L | 1 | True | 2160000 | 0 | 0 | 0 | none | PASS (1:pass) | 1342 | 951 | 873 | 3687.814 | 0 | 0 | 0 | 0 | -3.57 | -8.44 | +9.34 | 53.7 | 374.429 s/5 ms, 374.439 s/66 ms |
| 1200S | 1200S | 1 | True | 4266000 | 0 | 54000 | 0 | none | FAIL (1:fail, 2:fail, 3:fail, 4:fail) | 3845 | 416 | 338 | 3678.345 | 0 | 0 | 0 | 0 | -2.29 | -7.62 | +10.01 | 52.4 | 3629.922 s/3 ms |
| 1200L | 1200L | 1 | True | 4320000 | 0 | 0 | 0 | none | PASS (1:pass) | 1341 | 971 | 893 | 3685.92 | 0 | 0 | 0 | 0 | -2.58 | -9.6 | +10.01 | 53.0 | 0 |
| 2400S | 2400S | 1 | True | 8640000 | 0 | 0 | 0 | none | PASS (1:pass) | 3902 | 423 | 350 | 3676.268 | 0 | 0 | 0 | 0 | -4.24 | -13.67 | +9.71 | 52.5 | 881.929 s/5 ms |
| 2400L | 2400L | 1 | True | 8640000 | 0 | 0 | 0 | none | PASS (1:pass) | 1343 | 1064 | 990 | 3685.477 | 0 | 0 | 0 | 0 | -6.11 | -0.79 | +9.86 | 52.5 | 0 |
| 4800S | 4800S | 1 | True | 17280000 | 0 | 0 | 0 | none | PASS (1:pass) | 4103 | 1838 | 1764 | 3683.415 | 0 | 0 | 0 | 0 | 1.89 | -7.74 | +9.67 | 52.6 | 0 |
| C3200US | 3200US | 1 | True | 11520000 | 0 | 0 | 0 | none | PASS (1:pass) | 1749 | 349 | 349 | 3677.551 | 0 | 0 | 0 | 0 | 2.34 | -0.74 | not known | not known | 0 |
| C3200VS | 3200VS | 1 | True | 11520000 | 0 | 0 | 0 | none | PASS (1:pass) | 1751 | 344 | 344 | 3674.618 | 0 | 0 | 0 | 0 | -1.61 | -7.6 | not known | not known | 0 |
| C3200S | 3200S | 1 | True | 11520000 | 0 | 0 | 0 | none | PASS (1:pass) | 1747 | 342 | 342 | 3682.316 | 0 | 0 | 0 | 0 | 0.08 | -5.13 | not known | not known | 0 |
| C3200M | 3200M | 2 | False | 698112 | 0 | 10821888 | 0 | {"offset_bits": 0, "ber_at_offset": 0.0} | FAIL (1:fail, 2:fail, 3:fail, 4:fail) | 108 | 281 | 282 | 3676.145 | 0 | 0 | 0 | 0 | 2.92 | 3.03 | not known | not known | 288.299 s/5 ms, 288.309 s/48 ms, 755.183 s/4 ms, 1533.509 s/1 ms, 2502.139 s/1 ms |
| C3200L | 3200L | 1 | False | 5750784 | 0 | 5769216 | 0 | {"offset_bits": 0, "ber_at_offset": 0.0} | FAIL (1:fail, 2:fail, 3:fail, 4:fail) | 873 | 305 | 306 | 3677.062 | 0 | 0 | 0 | 0 | -2.66 | -5.09 | not known | not known | 1865.915 s/5 ms, 1865.925 s/39 ms, 2416.887 s/1 ms, 3361.23 s/1 ms |
| C3200VL | 3200VL | 1 | True | 11520000 | 0 | 0 | 0 | none | PASS (1:pass) | 1743 | 339 | 339 | 3681.88 | 0 | 0 | 0 | 0 | 1.77 | -2.56 | not known | not known | 0 |
| C4800US | 4800US | 1 | True | 17280000 | 0 | 0 | 0 | none | PASS (1:pass) | 1759 | 350 | 350 | 3674.801 | 0 | 0 | 0 | 0 | 0.79 | -3.33 | not known | not known | 0 |
| C4800VS | 4800VS | 1 | True | 17280000 | 0 | 0 | 0 | none | PASS (1:pass) | 1762 | 363 | 363 | 3676.926 | 0 | 0 | 0 | 0 | -3.94 | -12.39 | not known | not known | 0 |

**Passed 16 of 21. Failed 5: 75L, 600S, 1200S, C3200M, C3200L.**

The "Dropouts" column is the 1 ms audio scan (`tools/dropouts1ms.py`, from 1 s after the start to 1 s before the end of the on-air time, windows more than 20 dB below the median).
**Only five of those are a loss of RF** (I/Q level about 38 dB down to the noise floor, no zero samples): 75L 3000.17 s, 600S 1296.01 s, 600L 374.44 s, C3200M 288.31 s, C3200L 1865.93 s.
The short dips in 150S (372.52 s), 2400S (881.93 s) and 1200S (3629.92 s) show in the audio only, not in the I/Q. In 150S and 2400S the serial receiver logged a timing step there ("grid step", +6.23 ms, +7.08 ms) and went on.
The scan does not see a timing step without a level dip, or a fade of less than 20 dB.

## Invalid tries

Tries 1 and 2 of 75S, 75L and 150S were killed by the kernel out-of-memory killer: the decodes ran in the `claude-daemon.service` memory group (MemoryMax 9 GiB, shared with other sessions) three at a time
(`journalctl -k`, 6 "Killed process ... m110_lan" lines, 12:08:38Z to 12:12:48Z, each at the end of one of those tries). They say nothing about the bench. Tries 3 and 4 of the 7 modes that had failed ran one at a time in their own
user scope (`tools/clean.sh`); no out-of-memory kill after 12:12:48Z. 600S, 1200S, C3200M and C3200L gave the same bit figures in all four tries.

## Each failure

Positions are seconds from the start of the joined audio. "First bad position" is the first bit not delivered: burst start in `modem.log` + 0.6 s + delivered bits / bit rate (serial), or signal start in the audio + delivered bits / bit rate (Appendix C, preamble length not counted).

| Mode | Delivered | First bad position | What the recording shows there |
|---|---|---|---|
| 75L | 0 bytes. `hours_decode.py` stops with `KeyError: 'mode_decoded'` (`stderr3.txt`, `stderr4.txt`); `modem.log`: "burst of 3611.95 s not decoded (Missing 75 bps EOM; message incomplete)" | Blocks 0 to 608 decoded at 40 dB with 0 FEC mismatches; from block 609 (about 2997 to 3002 s) 3 to 7 dB with about 200 mismatches (`modem.log`) | RF loss 3000.169 s, 47 ms, I/Q to noise floor, no zero samples. 0.157 s after a file boundary (3000.000 s). Level before it -43.8 dBFS. Gaps 0. Drift at end -0.75 ppm |
| 600S | 735480 of 2160000 bits, exact prefix | 1295.55 s | RF loss 1296.008 s, 65 ms. Level -43.8 dBFS before and after. Gaps 0. Drift at end -0.2 ppm (recorder log near that time: -19.68 ppm at 1261 s, -25.54 ppm at 1321 s) |
| 1200S | 4266000 of 4320000 bits, exact prefix | 3626.44 s | **No loss of RF found.** Level -44.2 dBFS, no 1 ms window more than 1.9 dB below the median from 3625 to 3628 s. Last block 5924: 8.1 dB, 51 FEC mismatches. A 3 ms audio-only dip at 3629.92 s. Gaps 0. Drift at end -2.29 ppm. **Cause not known** |
| C3200M | 698112 of 11520000 bits, exact prefix of the longer of 2 bursts, no EOM | 287.60 s (signal start 69.44 s + 218.16 s) | RF loss 288.309 s, 48 ms. Gaps 0. Drift at end 2.92 ppm |
| C3200L | 5750784 of 11520000 bits, exact prefix, no EOM | 1865.32 s (signal start 68.20 s + 1797.12 s) | RF loss 1865.925 s, 39 ms. Gaps 0. Drift at end -2.66 ppm |

The Appendix C receiver's own output is deleted by `stream_rx.py`, so why its bursts ended is not recorded.

## Known items

- **Recorder drift.** At the end of each hour (`rx-*-run.json` `clock.drift_ppm`) it is between -10.68 (150L) and +4.43 ppm (75S); C4800VS -3.94 ppm. The running figure in `recorder.log` differs from the end figure (C4800VS last line -12.39 ppm; 600S reached -25.54 ppm mid-hour). Both columns are in the table.
- **Frequency offset.** The serial receiver measured +9.14 to +10.01 Hz in every serial hour (`modem.log` `foff`). Inside the 20 Hz proven in simulation.
- **Clock error.** All drifts are far inside the 50 ppm proven in simulation.
- **Transmitter.** Every `rb_play_*.json`: result ok, 0 underruns, 0 missing packets, 0 sequence gaps; `silent_loss_samples` 64701 to 107037 and `late_packets` 149567 to 247016 in every hour, passing and failing alike. Lowest buffer: C4800VS 5.1 ms (passed). Whether the RF losses come from the transmit side is **not known**; RB_PLAY.md line 102-103 says the player cannot see an overrun.

## Tool defects found (not changed)

- `hours_decode.py:30` raises `KeyError: 'mode_decoded'` when no burst carries data (75L). It still exits non-zero, so the verdict is right, but it prints no figures.
- For 600S and 1200S, `hours_decode.py` prints `"eom": true` while `modem.log` says "no EOM". `stream_rx.py` line 257 sets `eom` from the last data packet's order flag, not from the modem's EOM.

## Not known

SNR in 3 kHz for every mode; frequency offset and level for Appendix C; the cause of the five RF losses; the cause of the 1200S failure; whether the result repeats on another recording of the same mode.
