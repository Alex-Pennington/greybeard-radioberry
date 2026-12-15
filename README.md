# greybeard-radioberry

Radioberry + Radioberry Juice openHPSDR test station for the greybeard-ale / MARSCOM work (MIL-STD-188-110A modem, ALE).

The Radioberry streams I/Q over the openHPSDR protocol, so our software sets the receive passband (see greybeard-ale-public #82). The Juice board replaces the Raspberry Pi: it connects to the host over USB-C (FTDI FT2232H), and its host program loads the FPGA and serves openHPSDR to SDR software.

Upstream: [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x)

## Status (2026-12-15)

| Item | Status |
|---|---|
| Radioberry + Juice beta 2 | Ordered |
| QRP Labs LPF board, 6 LPF kits, 10 W amp, 20 W dummy load | In cart |
| ATU-100 tuner parts | Ordered |
| Everything else below | Not ordered |

## RF chain

Radioberry TX -> 10 W amp -> relay-switched low-pass filters -> SWR coupler -> T/R switch -> tuner -> antenna. The T/R switch returns receive to the Radioberry RX port.

| Part | Link | Price | Notes |
|---|---|---|---|
| Low-pass filter board | [QRP Labs Ultimate relay-switched LPF](https://shop.qrp-labs.com/ULPF) | $16 | 6 filter slots, 5 V DPDT relays |
| Filters | [QRP Labs LPF kit](https://shop.qrp-labs.com/LPF) | $4.60 each | 160, 80, 60, 40, 20, 10 m; 10 W rating |
| Amplifier | [QRP Labs 10 W HF linear](https://shop.qrp-labs.com/linear) | $26 | 26 dB gain, 1.8-30 MHz; 10 W at 12 V, 20 W at 13.8 V |
| T/R switch | [Pacific Antenna Easy TR Switch](https://qrpkits.com/eztrswitch.html) | $20 | 150 W, 160-6 m, keyed by grounding a control pin |
| SWR coupler | [Kits and Parts Universal SWR bridge V1.5](https://kitsandparts.com/bridge1.5.php) | not listed | 1.8-30 MHz, 1N5711 detectors; DC outputs to controller through a divider |
| Amp / filter controller | [pa3gsb RB2AMPController](https://github.com/pa3gsb/RB2AMPController) | build | Pi Pico + Ethernet; driven by the Juice software |
| Tuner | [N7DDC ATU-100](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards) | parts ordered | 7x7 relay L network; we drive it from an Arduino instead of the PIC, PC control over USB serial |
| Dummy load | QRP Labs 50 ohm 20 W | $8.50 | bench |

## Bench link to the FT-897D

| Part | Link | Notes |
|---|---|---|
| 2x 40 dB power pads | [30 W N-type attenuator, 40 dB](https://www.ebay.com/itm/274310391083) | FT-897D side only |
| Step attenuator | [Pacific Antenna 41 dB Step Attenuator](https://qrpkits.com/attenuator.html) | DC-200 MHz, 1 dB steps, 5 W continuous |

The Radioberry side needs no pad (about 10 mW out). Keep the 10 W amp out of the bench chain.

## Open items

- Johan's Juice filter-switch points are coarse (the 40 m filter is chosen from 6 to 8 MHz, which cuts a channel near 7.5 MHz). Set them from the measured cutoff of each built filter.
- Trace the RB2AMPController 10-pin LPF header (ULN2803 drivers) against the 5 V relays on the QRP Labs board.
- Drive: the Radioberry gives about +10 dBm, so the amp makes about 4 W at 12 V. A driver to about +14 dBm is needed for 10 W.
- Ask the seller whether the Radioberry FPGA is 10CL016 or 10CL025 (both are supported).
