## 2026-12-23

Session: pool job recorder-hw-1223-3f64. **Unfinished: the job is withdrawn and goes to a cloud worker.**

Changed: `tools/rx_record.py` has `--benchmark` (synthetic source, one JSON line, no radio);
`tools/test_rx_record.py` has two tests for it.

Verified, on an x86 computer with synthetic signals and a simulated radio only:

- Before the change, in `tools/`: `python3 -m unittest test_rx_record test_rb_rx test_rb_tx_load`: 47 tests, OK.
- Before the change, in `tools/ale/`: `python3 -m unittest test_rb_ale_radio`: 3 tests, OK, 1 skipped
  (`ALE_BIN` and `ALE_PLAN` not set).
- After the change: `python3 -B -m unittest test_rx_record.Benchmark`: 2 tests, OK.
  The full suite has not run since the change.

`rx_record.py --source synthetic --benchmark --rate R [--audio] --format cs16`, 60 s each, x86 (6 cores),
not a Raspberry Pi. Longest stall 30.05 s in every run.

| Rate | Audio | CPU s per signal s | Peak MB | Peak MB, buffer full | Bytes/s written |
|---|---|---|---|---|---|
| 48 kHz | no | 0.0068 | 35.4 | 41.2 | 192000 |
| 48 kHz | yes | 0.0156 | 36.0 | 44.1 | 288001 |
| 96 kHz | no | 0.0056 | 35.7 | 47.6 | 384000 |
| 96 kHz | yes | 0.0258 | 36.6 | 52.4 | 480001 |
| 192 kHz | no | 0.009 | 36.4 | 60.1 | 768000 |
| 192 kHz | yes | 0.0355 | 38.7 | 69.7 | 864001 |

Next: the "Minimum hardware" section of `docs/RX_RECORD.md`, the file and sidecar fields needed to decode
elsewhere, `cs24_32` and simulated-radio measurements, a real-time stall check, and a full test run.
No issues filed.
