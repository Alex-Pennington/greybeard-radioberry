# Progress

## 2026-12-29 — tyr-radioberry-hours21-1229

**What changed**

- `docs/hours21-decode/`: decode report of the 21 hours recorded on 24 and 25 December 2026 (`README.md`), the per-mode table, the tool output of every try, the receiver logs, the file checks, the adversarial review and the scripts. Text files only. Issue #30, pull request #31.
- No code change. `tools/hours_decode.py` is unchanged.

**Result**

- 16 of 21 modes pass. 75L, 600S, 1200S, C3200M and C3200L fail with no wrong bits: each receiver stops delivering data. Four of the five stop at a 40 to 68 ms loss of the RF signal in the recording. The 1200S cause is not known.
- Modem build mARScom-modem 7277795 (named by the mARScom lead), built for x86 on Munin; the signals were made with 60b761e.

**Verified, with the command**

- Per hour: `python3 -I tools/prep_hour.py HOURDIR OUT` — every file matches `MANIFEST.sha256` and its sidecar; `MODE.bin` matches `hour.json` `payload_sha256`; audio joined contiguous. `problems` empty in all 21 `prep.json`.
- Per mode: `python3 -I tools/hours_decode.py BUNDLE MODE.json AUDIO.wav WORK` — exit 0 for 16 modes; exit 1 in every valid try for the 5 that fail, with identical bit figures.
- Tries 1 and 2 of 75S, 75L and 150S are invalid: `journalctl -k` shows 6 out-of-memory kills of `m110_lan` in the `claude-daemon.service` memory group (MemoryMax 9 GiB). Reruns one at a time in a separate user scope: no kill.
- A separate review agent checked 11 claims against the raw files: 9 confirmed, 2 corrected (`docs/hours21-decode/review/review.md`).

**Next**

- The source of the short RF losses: issue #32 (not opened by this session).
- `hours_decode.py` defects, reported in the README and not changed: `KeyError: 'mode_decoded'` when no burst carries data; `eom` printed from the packet-order flag. Recorded in `docs/hours21-decode/README.md`, *Tool defects found*; no issue filed.

**Sessions started today:** none. One in-process review agent, finished.

**Token figures:** not recorded. `python3 ~/claude-doctor/tools/weekly-tokens.py` does not exist on Munin: "can't open file '/home/rayven/claude-doctor/tools/weekly-tokens.py'".

## 2027-01-02 — tyr-radioberry-alone-0102-0642

**What changed**

- No repository file changed. The work was running and supervising the 78-hour series, and it left tools on Saga outside the repository, in `~/self-series-keeper/`: `nas.sh` (moves each decoded hour from Munin to the NAS share `uror`, folder `radio/radioberry-series-78`: copy, read back from the NAS, SHA-256 of every file, then remove only the large recording on Munin), `nas-first.sh` (one-time run for the first try of C4800S), `gap.sh` (decodes named hours in a time window on Munin, moves them, holds all again), `look.py` (looks for a foreign signal in a recording at given UTC times), `lane` (which `munin-turn-N.lock` the decode service waits in), and the files `hold` and `nas-hold`.
- The repository's `tools/series_keeper.py` is not the file in use on Saga: that one has local changes `STORE_LIMITS` and `KEEPER_PART`.

**State at the end of the session**

- The series is stopped on Alex's order at 14:26 UTC, hour D1U cut off by `sudo systemctl stop self-series`. It does not count and is sent again. 26 hours count, all decoded exactly, all recordings on the NAS. 52 modes are left. The first try of C4800S is on the NAS too and does not count.
- The cut timer of D1U fired at 14:32:20 UTC: at 14:32:50 no `self-*` timer is left, `pinctrl get 27` reads low, and no player runs. The documentation calls for a restart of the Pi after an interrupted hour. It is not restarted.
- Starting the transmission again needs Alex's order and a new answer from him in the question dialog, with the bench state named in the question.
- mARScom T6 runs on Gangleri and Har from about 14:45 UTC, with the all-clear given at 14:27. The mARScom lead reports its end.
- Whether Gangleri's frames of 13:31:31 to 13:31:57 UTC are in the recording of D1U is not known: that hour was stopped before it could be stored and looked at. Har's frames of 13:10 UTC are not in the recording of D0L (noise outside the signal +0.02 and -0.01 dB).

**Verified, with the command**

- `bash -n nas.sh nas-first.sh gap.sh decode.sh start.sh` — exit 0 for each; `python3 -m py_compile look.py` — exit 0.
- Each hour moved to the NAS: `sha256sum --strict -c` of the list read back from the NAS, and the count of files — passed for all 27 recordings: the 26 hours that count and the first try of C4800S (`grep -c 'removed on Munin,' nas.log` gives 27, and the NAS folder holds 27 tar files).
- `python3 ~/self-series-keeper/look.py FOLDER` on D0M: 0 events; on D0L at the 13:10 UTC frames: no rise.
- The correction of `gap.sh`, which waits for the keeper's clean-up after EXACT: two full runs, C12800US and D0S. Both hours were decoded, cleaned up and moved without help.

**What is next**

- Alex's order to resume, then the restart question (see above). Not filed as an issue: it is his decision.
- After the series: report to Skuld and Alex (78 hours, decodes, temperature, `/run/rb-host.log` on the Pi copied before any restart).
- Status text in `docs/SELF_SERIES.md` and `docs/README.md` ("Simulated only so far") by pull request.
- Five hours from December had a loss of RF (75L, 600S, 600L, C3200M, C3200L) and 1200S failed for an unknown reason. Recording any of them again is a new transmission and needs Alex's yes. Not proposed to him yet.
- The old player in `~/tools` on the Pi is still there. Nobody has approved changing it.
- Clean up when nothing needs them: Munin `~/self-series-store`, `/scratch/self-record`, `/scratch/self-series`, `/scratch/self-series-78` (small result files stay until the end); Saga `~/self-record-trial`, `~/self-series-keeper/nas/`.
- Open issues #6, #7 and #8 are not part of this task.

**Sessions started this day:** none. No workers.

**Tokens** (`python3 ~/claude-doctor/tools/weekly-tokens.py 2027-01-02T06:42 --json …`, exit 0): 109 requests, peak context 245,140, 0 compactions, no workers; input 300, cache creation 768,623, cache read 17,843,011, output 72,437.
