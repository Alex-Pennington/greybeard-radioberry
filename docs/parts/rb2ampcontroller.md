# RB2AMPController (amplifier and filter controller)

Johan PA3GSB's controller board for a Radioberry amplifier: a Raspberry Pi Pico (RP2040) with a LAN8720 Ethernet module. It takes commands from the Juice host program over TCP and switches the PA bias, the T/R relay line, the low-pass filters and a fan, and reads forward/reverse voltages and temperature.

- Project: [pa3gsb/RB2AMPController](https://github.com/pa3gsb/RB2AMPController)
- Firmware: [firmware/rb2ampcontroller/main.c](https://github.com/pa3gsb/RB2AMPController/blob/d4eafb9ef395d814eba50a008d92baee8b0b216c/firmware/rb2ampcontroller/main.c)
- Board release beta 0.1: [hardware/release/beta0.1](https://github.com/pa3gsb/RB2AMPController/blob/d4eafb9ef395d814eba50a008d92baee8b0b216c/hardware/release/beta0.1) (schematic PDF `schema/RB2AMPController.pdf`, gerbers, BOM PDF, position files, [README.txt](https://github.com/pa3gsb/RB2AMPController/blob/d4eafb9ef395d814eba50a008d92baee8b0b216c/hardware/release/beta0.1/README.txt))
- KiCad source: [hardware/RB2AMPController.xml](https://github.com/pa3gsb/RB2AMPController/blob/d4eafb9ef395d814eba50a008d92baee8b0b216c/hardware/RB2AMPController.xml) (netlist, Eeschema 7.0.7, 10/9/2023) and [RB2AMPController.kicad_pcb](https://github.com/pa3gsb/RB2AMPController/blob/d4eafb9ef395d814eba50a008d92baee8b0b216c/hardware/RB2AMPController.kicad_pcb)
- ULN2803A datasheet: [TI SLRS049H](https://www.ti.com/document-viewer/uln2803a/datasheet)

## License

No LICENSE file. **Link only.**

## Known PCB fault: LPF driver footprint (read this before building)

The schematic uses a ULN2803 (18 pins, 8 channels) for the LPF driver U201, but the PCB footprint is SOIC-16. Johan's release note says so: "The schema does contain a 18 pin / 8 channel IO driver; but the footprint i selected was 16 pins."

The beta 0.1 copper (gerbers) shows what that does. U201 pads 1-8 are inputs I1-I8, pad 9 GND, pad 10 COM (+12 V), pads 11-16 are outputs O8-O3 going to LPF header J201 pins 9-4. Outputs O1 and O2 have no pads, so **J201 pins 2 and 3 (the 160 m and 80 m lines) are not driven on the built board.** The BOM part (`ULN 2003D1013`, a 7-channel ULN2003) does not match the footprint's pad order either: a ULN2003 in SOIC-16 has GND on pin 8 and COM on pin 9.

What this means for us: as built, the controller can only select 60, 40, 20 and 10 m filters (plus two spare outputs). To get 160 and 80 m, either fit a ULN2803 in SOIC-18 dead-bug style on the 16 pads and wire its pins 17 and 18 (O2, O1) to J201 pins 3 and 2, or drive those two filters from spare outputs (J201 pins 8 and 9) and change the LPF codes in both firmwares.

## Key facts read from the sources

| Item | Value | Where read |
|---|---|---|
| Supply | +12 V on J101. LD1117 regulators make 5 V (Pico VBUS) and 3.3 V | netlist |
| Network | LAN8720 RMII module on J301 (2x7). Fixed IP 169.254.19.101, mask 255.255.0.0, TCP port 4242; an httpd is also started | main.c |
| LPF driver | MCP23008 I2C expander (U202, address 0x20, on Pico GPIO2/3) feeding U201. Outputs written only when not transmitting | netlist; main.c |
| LPF header J201 | 1x10: pin 1 = +12 V, pins 2-9 = driver outputs O1-O8 (open collector, sink to ground), pin 10 = GND. See the fault above | netlist; gerbers |
| TX line J202 | Pin 2 = drain of N-MOSFET Q201 (gate on GPIO17), 10 k pull-up to +12 V; pulled to ground while the TX relay output is on. Pin 1 GND | netlist |
| Bias line J205 | Pin 2 = drain of Q202 (gate on GPIO16), 10 k pull-up to +12 V; pulled to ground while bias is on. Pin 1 GND | netlist |
| Sequencing | On: 15 ms, TX line on, 15 ms, bias on. Off: reverse order | main.c |
| Forward / reverse inputs | J209 Ufwd and J212 Urev: 20 k series, 10 k to ground (divide by 3), Schottky clamps, into ADC0 (GPIO26) and ADC1 (GPIO27). ADC reference is an LM4040-3.0 (3.0 V) | netlist |
| Temperature | J204: MCP9808 breakout (Adafruit 1782 per the code comment) at I2C 0x18 on GPIO4/5. **Required**: if it can't be read, the firmware reports a temperature fault and keeps the PA off | main.c |
| Fan | J210, 12 V, PWM from GPIO1. 100% above 25 °C or on a fault, otherwise 50% | main.c; netlist |
| Unused inputs | J203 "Current" goes straight to ADC2 (GPIO28); J206 "Voltage Check" (330 k / 10 k divider) goes to GPIO19. Neither is read by the firmware | netlist; main.c |
| BOM | `hardware/bom/bomassembly.csv` lists parts from an HL2-style board (MCP9700, MAX11613, MCP4662, NUD3124) that are not on this netlist. Use the release BOM PDF and the netlist instead | repo |

## Where it sits in the RF chain

Not in the RF path. It keys the T/R switch and the linear's bias, picks the low-pass filter, and reads the SWR bridge. Wiring details: [interfaces.md](../interfaces.md).
