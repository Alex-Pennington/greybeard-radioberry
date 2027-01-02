# greybeard-radioberry

Radioberry + Radioberry Juice openHPSDR test station for the greybeard-ale / MARSCOM work (MIL-STD-188-110A modem, ALE).

The Radioberry streams I/Q over the openHPSDR protocol, so our software sets the receive passband (see greybeard-ale-public #82). The Juice board replaces the Raspberry Pi: it connects to the host over USB-C (FTDI FT2232H), and its host program loads the FPGA and serves openHPSDR to SDR software.

Upstream: [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x)

Boards in hand? Start with the receive-only [first power checklist](docs/FIRST_POWER.md). The agent on saga follows the [agent plan](docs/AGENT_PLAN.md).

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
| Low-pass filter board | [QRP Labs Ultimate relay-switched LPF](https://shop.qrp-labs.com/ULPF) | $16 | 5 filter slots, 5 V DPDT relays |
| Filters | [QRP Labs LPF kit](https://shop.qrp-labs.com/LPF) | $4.60 each | 80, 60, 40, 20, 10 m; 10 W rating. 160 m is left out: the board has five slots |
| Amplifier | [QRP Labs 10 W HF linear](https://shop.qrp-labs.com/linear) | $26 | 26 dB gain, 1.8-30 MHz; 10 W at 12 V, 20 W at 13.8 V |
| T/R switch | [Pacific Antenna Easy TR Switch](https://qrpkits.com/eztrswitch.html) | $20 | 150 W, 160-6 m, keyed by grounding a control pin |
| SWR coupler | [Kits and Parts Universal SWR bridge V1.5](https://kitsandparts.com/bridge1.5.php) | not listed | 1.8-30 MHz, 1N5711 detectors; DC outputs to controller through a divider |
| Amp / filter controller | [Our own, Arduino Nano and a driver chip](amp-controller/README.md) | build | USB to the Pi 4; tested in simulation only. Replaces the RB2AMPController |
| Tuner | [N7DDC ATU-100](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards) | parts ordered | 7x7 relay L network; we drive it from an Arduino instead of the PIC, PC control over USB serial |
| Dummy load | QRP Labs 50 ohm 20 W | $8.50 | bench |

## Version 2: a 2 W radio on a separate amp base

Decided by Alex on 2026-12-24. The case design is drawn; nothing here is built or measured. The two boxes come apart and join on the front with short jumpers.

One filter board serves both boxes, because the amp's output returns through the filters in the top box:

Radioberry TX -> 2 W preamp -> AMP OUT socket -> resistor attenuator -> 10 W amp -> AMP IN socket -> filters -> T/R switch -> radio ANT socket -> SWR coupler -> tuner -> antenna.

- Top box: Pi, Radioberry, preamp, filters, T/R switch, controller. By itself, a short coax joins AMP OUT to AMP IN and the antenna goes on the radio's own ANT socket.
- Amp base: resistor attenuator, 10 W amp, SWR coupler, tuner and its Nano.
- Front jumpers: three coax and one data cable. The data cable also has to carry the amp's bias control and temperature reading.

Resistor attenuator, about 18 dB: 62 ohm 3 W to ground on the radio side, 200 ohm 1 W in series, 62 ohm to ground on the amp side. Film or metal oxide, not wirewound. It turns 2 W into about 29 mW; the amp wants 25 to 30 mW. It also limits the damage if a transmission comes out too strong, which was seen after a driver load ([characterization](docs/CHARACTERIZATION.md)).

The filter kits are rated for at least 10 W, so run the amp from 12 V at 10 W or less, not at its 20 W, 13.8 V setting. Do not key the amp unless AMP IN and the antenna are connected.

## Open items

- Johan's Juice filter-switch points are coarse (the 40 m filter is chosen from 6 to 8 MHz, which cuts a channel near 7.5 MHz). Set them from the measured cutoff of each built filter.
- Trace the QRP Labs board's 2x5 control header before wiring it to our controller.
- Drive: the Radioberry gives about +10 dBm, so the amp makes about 4 W at 12 V. A driver to about +14 dBm is needed for 10 W.
- Ask the seller whether the Radioberry FPGA is 10CL016 or 10CL025 (both are supported).
