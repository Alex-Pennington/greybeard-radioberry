# Radioberry 2.x (radio board)

The radio itself: an AD9866 12-bit transceiver front end and an Intel Cyclone 10LP FPGA running HL2-derived gateware. It speaks openHPSDR protocol 1. On this station it plugs into the Radioberry Juice instead of a Raspberry Pi.

- Project: [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x)
- Wiki: [Radioberry-2.x wiki](https://github.com/pa3gsb/Radioberry-2.x/wiki)
- Latest board release: [hardware/radio/release/beta5](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/hardware/radio/release/beta5) (schematic PDF in `scheme/`, gerbers, BOM, position files)
- Schematic source: [hardware/radio/Radioberry.xml](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/hardware/radio/Radioberry.xml) (KiCad netlist, Eeschema 5.1.6, dated 1-10-2020)
- AD9866 datasheet: [docs/AD9866.pdf in the upstream repo](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/docs/AD9866.pdf) (Analog Devices; link only)

## License

The repository has no LICENSE file. Only `juice/firmware*/radioberry.c` carries a license header (the Unlicense). Treat the hardware files, gateware and documents as all rights reserved: **link only, nothing copied here.**

## Key facts read from the sources

| Item | Value | Where read |
|---|---|---|
| Frequency range | 0-30 MHz (AD9866 with DDC/DUC in the FPGA) | wiki Home |
| FPGA | Cyclone 10LP, 10CL016 or 10CL025 | wiki Home; `radioberry.props` requires `fpga=CL016` or `fpga=CL025` |
| Supply | +5 V on CN302 pins 2 and 4 (the 2x20 Pi-style header). On-board LD1117 regulators make 2.5 V, 3.3 V and 1.2 V | radio netlist |
| RX port | X401 SMA. Path: C401, LC low-pass (L401/L402 330 nH, C403 100 pF, C405 180 pF, C406 10 pF), D401 TVS, T402 8:1 transformer, AD9866 RX inputs | radio netlist |
| TX port | X402 SMA, a separate connector. Path: AD9866 IOUT, T401 1:1 transformer, Murata NFM21C filters F401/F402, C402 | radio netlist |
| TX output level | **Not found.** No dBm figure in the repo, the wiki or the netlist | see below |
| Reference oscillator | X400 TCXO; frequency not given in the netlist | radio netlist |
| IO header CN301 | 2x10, marked DNI in the netlist. Pin 13 PTT in, 14 key in, 3 PTT out / preamp ext T/R, 4 preamp int T/R, 7 preamp bias, 1 = 5 V, 2 = 3.3 V, 19/20 GND. "Signals are not buffered and are directly connected to the FPGA" | wiki Radioberry-In-Output |
| I2C filter boards supported by the gateware | Alex filter 0x21 (PCA9555), VA2SAJ 0x22, N2ADR 0x20 | wiki Radioberry-In-Output |

## Where it sits in the RF chain

TX SMA (X402) drives the 10 W linear. RX SMA (X401) takes receive from the T/R switch's receive side. RX and TX are separate ports, so no T/R relay is needed at the radio itself.

## Notes for bring-up

- The README's "+10 dBm" drive figure is not from any Radioberry source. Measure TX output into the 20 W dummy load (or a power meter through an attenuator) before choosing a driver for the 10 W linear.
- The CN301 lines are bare 3.3 V FPGA pins. Do not wire anything above 3.3 V to them.
- FPGA size (CL016 or CL025) must be known before the Juice software will start; it is set in `radioberry.props`.
