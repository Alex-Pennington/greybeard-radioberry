# Radioberry Juice (beta 2)

Carrier board that replaces the Raspberry Pi. An FTDI FT2232H connects the Radioberry to a host computer over USB-C; the host program loads the FPGA gateware through one FTDI channel, streams samples through the other, and serves openHPSDR protocol 1 to SDR software on the network. It also talks to the RB2AMPController over TCP.

- Hardware release: [hardware/juice/release/beta2](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/hardware/juice/release/beta2) (schematic `scheme/radioberry-juice.pdf`, gerbers, BOM, assembly photos of the J5 connector orientation)
- Schematic source: [hardware/juice/radioberry-juice.xml](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/hardware/juice/radioberry-juice.xml) (Eeschema 5.1.8, dated 21-11-2021)
- Host software (current, with build and install guides): [juice/firmware-extended](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/juice/firmware-extended): start at its [README](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/juice/firmware-extended/README.md), then [BUILD-README](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/juice/firmware-extended/BUILD-README.md) and [FTDI-LINUX-README](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/juice/firmware-extended/FTDI-LINUX-README.md)
- Older host software: [juice/firmware](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/juice/firmware) (same `pa.c`, fewer docs)
- Windows setup guide for beta 2: [juice/releases/dev/beta2](https://github.com/pa3gsb/Radioberry-2.x/blob/39f6351f167e7dc3925debac8bf07ec9392cf4df/juice/releases/dev/beta2)

## License

No LICENSE file in the repository. `radioberry.c` has an Unlicense header; the other source files, the schematic and the gateware do not. **Link only.**

## Key facts read from the sources

| Item | Value | Where read |
|---|---|---|
| USB | FT2232H (U3), USB-C. USB VBUS feeds an LD1117 3.3 V regulator (U5) for the FT2232H only; **USB does not power the radio** | Juice netlist |
| DC input | Barrel jack CN1, then SMBJ18CA TVS (D1), 3 A / 20 V polyfuse (F1), DMP3099L reverse-protection P-FET (Q1), LMZ22005 5 V buck (VR1), ferrite FB4, then +5 V to J5 pins 2/4 | Juice netlist |
| 5 V option | Jumper J1 "OPEN" bypasses the buck. The schematic PDF says "Options: +12V / +5V (DNI regulation circuit.)": fit the regulator for 12 V input, or leave it off and feed 5 V | schematic PDF |
| Radio connector | J5, 2x20. FT2232H channel A data bus (DATA0-7, RXF#, TXE#, RD#, WR#, OE#, SI, CLKOUT) and channel B FPGA configuration (NCONFIG J5.13, NSTATUS J5.37, CONF_DONE J5.15, DCLK J5.18, DATA0 J5.33) | Juice netlist |
| Expansion header | DB1, 10 pins: EXT_GPIO_0..2, EXT_CLK_IN, +3.3 V, +5 V, GND. Jumpers J3/J4 link J5.3 and J5.5 to EXT_GPIO_0/1 | Juice netlist |
| EEPROM | 93LC56B (U4), holds the FTDI descriptors. The host opens the channels by description "radioberry-juice A" (stream) and "radioberry-juice B" (gateware) | Juice netlist; `radioberry.c` |
| Gateware | Binaries only: `gateware/CL016/radioberry.rbf` and `gateware/CL025/radioberry.rbf`. No Juice gateware HDL source was found in the repo | repo search |
| Config file | `radioberry.props`: `call=`, `locator=`, and required `fpga=CL016` or `fpga=CL025` | `radioberry.props` |
| Linux build | Bundled FTDI D2XX 1.4.35 for each Linux architecture; `make -f linux-Makefile`, then `bash install-linux.sh --dry-run` and `sudo bash install-linux.sh`; run as `radioberry-juice` | firmware-extended README |

## Amplifier control (pa.c)

The Juice host program is the only thing that talks to the RB2AMPController. Full message format and LPF codes are in [interfaces.md](../interfaces.md).

- It connects as a TCP client to 169.254.19.101 port 4242. The host needs an address on 169.254.0.0/16 on the interface the controller is plugged into.
- **If the controller is not reachable when the program starts, the amplifier thread exits and does not retry.** Power the controller and its network link first, then start `radioberry-juice`.
- If the controller reports a temperature fault, the program clears MOX (no transmit).
- Filter choice is a fixed frequency table with the comment "need to think about the frequencies!!!!! todo". See [interfaces.md](../interfaces.md#lpf-codes-and-the-frequencies-that-select-them).
- Forward and reverse power are computed as watts = V² / 0.018139, where V is the ADC pin voltage computed with a 3.3 V reference. The controller board's ADC reference is 3.0 V (LM4040-3.0), so the displayed power needs calibrating; see [interfaces.md](../interfaces.md#swr-bridge-to-controller-adc).

## Where it sits in the RF chain

Not in the RF path. It powers and hosts the Radioberry, and commands the amplifier controller over Ethernet.

## Notes for bring-up

- An earlier note said to remove R777 for a preamp. There is no R777 in the Juice schematic or anywhere in the repo, so ignore it unless the seller says otherwise.
- Ask the seller which FPGA (CL016 or CL025) is fitted, and whether the 12 V buck (VR1) is fitted or the board expects 5 V.
