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
