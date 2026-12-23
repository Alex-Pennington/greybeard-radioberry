# Radioberry characterization, 2026-12-23

Radioberry (10CL025, gateware 73.4) on a Raspberry Pi 4. Dummy load on RF-OUT, no amplifier. Transmit
tests were made with nothing on RF-IN.

**No RF test gear was used.** Transmit levels are what leaks from the transmitter into the open
receiver. They show changes and ratios, not power. The leak grows with frequency.

## Receive

| Item | Result |
|---|---|
| Frequency error | 0.07 ppm against WWV at 10 MHz ([details](PI4_FIRST_RECEIVE.md)) |
| Noise, input open, 20 dB gain | -149 dBFS/Hz at 2-13 MHz, rising to -146 at 29 MHz |
| Noise, antenna on, 20 dB gain | -134 to -140 dBFS/Hz below 21 MHz; -141 to -145 at 22-29 MHz |
| Gain steps, 0 to 48 dB | 48.1 dB measured overall; single 4 dB steps read 2.5 to 5.6 dB |
| Radio's own spurs, input open | At most -110 dBFS. Strongest: 1.997, 15.36, 19.20, 24.576, 23.04, 21.504 MHz; all but the first are multiples of 0.768 MHz |

**Interference from the antenna side.** With the antenna on there is a comb every 30.49 kHz, 15 dB above
the local floor on average from 1.8 to 4 MHz, up to -86 dBFS. It disappears with the antenna off, so it
is not made by the radio or the Pi. The pattern is typical of a switching power supply.

## Second receive antenna

Connected 2026-12-23, swept at 11:18 UTC, about 25 minutes after the first antenna. Same settings, 20 dB
gain, no clipping. Part of any difference can be the change in propagation over that time.

| Signal to noise, dB | First antenna | Second antenna |
|---|---|---|
| WWV 5 MHz | 9 | 37 |
| WWV 10 MHz | 5 | 42 |
| 4.840 MHz broadcast | 19 | 54 |
| 5.850 MHz broadcast | 28 | 67 |
| 7.780 MHz broadcast | 1 | 48 |

- WWV is confirmed on 10 and 5 MHz by its tick, 100 Hz time code and 600 Hz tone. On 2.5 MHz there is a
  carrier and the 100 Hz time code, but no clear tick. Nothing on 15 MHz.
- The noise floor is 9 to 24 dB above the open input across HF, so the antenna sets the noise, not the
  radio.
- The 30.5 kHz comb is still there, about 12 dB above the floor from 1.8 to 4 MHz and 5 dB from 4 to
  7 MHz. Above 7 MHz it is no longer visible.

## Transmit

| Item | Result |
|---|---|
| Frequency | On the set frequency |
| Unkey | Carrier gone within about 22 ms of the last keyed packet |
| Drive register | 0 to 240 covers 17 dB, about 1.1 dB per step of 16, uneven. Drive 0 still transmits |
| Sample amplitude | Follows the setting to 30 dB down, within about 6 dB; the low readings are the least certain |
| Unwanted sideband and carrier | More than 70 dB below the tone |
| Two-tone IM3, full drive | About -38 dBc below each tone, at 7.1 MHz and high receive gain |
| 2nd harmonic, 7.1 MHz | About -25 dBc after allowing for the leak's slope (-15 dB as read) |
| 2nd harmonic, 14.1 MHz | About -13 dBc after the same allowance (-6 dB as read) |

- **Low-pass filters are required before any antenna.** The harmonic figures are rough, but they did not
  change with 24 dB of receive gain, so they come from the transmitter.
- **Transmit is mirrored as well as receive.** A tone sent at +1500 Hz came out at -1500 Hz. Conjugate
  the samples in both directions.

## Behaviour to know

- **The first session after loading the driver ignores the gain setting** (seen on two loads) and its
  first transmission was about 20 dB stronger than the drive setting calls for. Run a short receive session after each load.
- Below about 20 dB of receive gain, very weak signals are smaller than one step of the 12-bit
  converter and their levels are not reliable.
- The host program keeps the radio keyed if its client dies while transmitting. `tools/rb_tx_load.py`
  has a separate process that resets the FPGA in that case. The reset command was tried on the real
  board while receiving; the trigger was tested against a fake radio.

## Not measured

Output power, true harmonic levels, receiver sensitivity in dBm, and anything with an amplifier. These
need a power meter, an oscilloscope or a spectrum analyzer.

## How to repeat

Receive sweep: `tools/rb_sweep.py`. One transmit shot: `tools/rb_tx_load.py --dummy-load-confirmed`.
Recordings are on the Pi in `~/rec`.
