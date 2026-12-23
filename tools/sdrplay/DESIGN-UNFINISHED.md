# SDRplay source: design notes, UNFINISHED

**Unfinished.** The job was withdrawn before any code was written. Nothing here is built or tested.
No real receiver was used. These are notes for whoever takes the job up.

## Decisions reached

- Receiver rate 2304000 S/s (12 x 192000). Zero IF, AGC off, IF bandwidth 200 kHz.
- No API decimation. Its averaging mode is a boxcar: about -30.6 dB (calculated) at 576 kHz - 15 kHz
  for a factor of 4. Its half-band mode has no response in the API guide, so it cannot be shown to
  meet 80 dB.
- Proposed chain: integer CIC, order 4, /12 (uint32 modular arithmetic: 16 + 4 log2 12 = 31 bits), to
  192 kHz. Then one float FIR at 192 kHz: a 3-tap droop compensator, convolved with a Kaiser lowpass for
  /2 (96 kHz) or /4 (48 kHz).
- Protected band +-15 kHz at every output rate. The default tuner offset is +10000 Hz, so the recorder
  takes `--audio-offset-hz -10000`.
- Gaps: zeros go into the decimator at the input rate. The output samples whose time falls in the gap are
  held back, and an event on a second file descriptor gives their position and count. The recorder fills
  them itself through `emit(samples, lost, cause)`, so `record()` does not change. Each event is written
  before the samples that follow it.
- Comparison still to measure: a single-stage polyphase FIR, at about 7, 8 and 15 multiply-adds per input
  sample per component for 192, 96 and 48 kHz (calculated), against the CIC chain, at about 4 integer adds
  and 1 multiply-add.

## Calculated with NumPy, the analytic responses (not measured on code)

| Item | Result |
|---|---|
| CIC alias rejection into +-15 kHz, worst (around 192 kHz) | -85.8 dB; -110 dB or better beyond |
| CIC droop at 15 kHz, uncompensated | -0.35 dB |
| With compensator [a, 1-2a, a], a = -0.17, 0 to 15 kHz | -0.005 to +0.0015 dB |

## Facts from mARScom-station (read, not copied)

- `src/sdr_model.h` and `src/iq_source.h` are not on its main branch. They are on its branch
  `feat/har-unsaved-main-20261220`.
- The station code reports these on-air behaviours of `firstSampleNum`, and handles them:
  - a misread of exactly one ring lap (3072 blocks), plus or minus a few hundred samples;
  - re-delivered stale blocks, with the same counter and the same samples;
  - one-block glitches, so a jump is believed only when the next block continues from it.
- The PowerOverloadChange event must be acknowledged with `Update_Ctrl_OverloadMsgAck`.
