# Interfaces and wiring

How the parts connect, traced from the sources listed in [sources.md](sources.md). Every fact below names where it was read. Where a source does not give a fact, this page says so and names where I looked.

## Juice to RB2AMPController (TCP)

The Juice host program (`juice/firmware-extended/pa.c`) is a TCP client; the controller (`firmware/rb2ampcontroller/main.c`) is the server.

| Item | Value |
|---|---|
| Controller address | 169.254.19.101, mask 255.255.0.0, TCP port 4242 (fixed in firmware) |
| Host side | Needs an address in 169.254.0.0/16 on the interface the controller is cabled to |
| Start order | Controller first. If the Juice program can't connect at startup, its amplifier thread exits and does not retry |
| Message size | 20 bytes each way |

### Command, Juice to controller

| Byte | Meaning |
|---|---|
| 0-3 | Header `00 00 EF FE` |
| 4 | State: `0x0F` standby (SDR software not running), `0xFF` active. The controller also accepts `0x00` off |
| 5 | PTT: `0xFF` when MOX is set, else `0x00`. The controller honours PTT only in the active state |
| 6 | LPF code (table below) |

### Reply, controller to Juice

| Byte | Meaning |
|---|---|
| 0-3 | Header `00 00 EF FE` |
| 4 | Firmware version (`0x01`) |
| 5 | `0xFF` = temperature fault (also set when the MCP9808 can't be read). Juice then clears MOX |
| 6 | Temperature, °C |
| 7-8 | Forward ADC reading, 12 bits, high byte first |
| 9-10 | Reverse ADC reading, 12 bits, high byte first |

## LPF codes and the frequencies that select them

The codes are a bit mask, and the two firmwares agree. The table in the RB2AMPController README (codes 0x01-0x06) does not match either firmware; go by the code.

The frequency points are in `pa.c` `handleLPFs()`, with the author's comment "need to think about the frequencies!!!!! todo". The controller writes the code to MCP23008 GP7-GP0, which drive driver inputs I1-I8; output On goes to LPF header J201 pin n+1.

| TX frequency (pa.c) | Code | MCP23008 pin | Driver output | J201 pin | Driven on the beta 0.1 PCB? |
|---|---|---|---|---|---|
| above 1 to 3 MHz | `0x80` 160 m | GP7 | O1 | 2 | **No** (no pad, see below) |
| above 3 to 4 MHz | `0x40` 80 m | GP6 | O2 | 3 | **No** |
| above 4 to 6 MHz | `0x20` 60 m | GP5 | O3 | 4 | Yes |
| above 6 to 8 MHz | `0x10` 40 m | GP4 | O4 | 5 | Yes |
| above 8 to 15 MHz | `0x08` 20 m | GP3 | O5 | 6 | Yes |
| above 15 MHz | `0x04` 10 m | GP2 | O6 | 7 | Yes |
| (none) | spare | GP1 | O7 | 8 | Yes, unused |
| (none) | spare | GP0 | O8 | 9 | Yes, unused |
| 1 MHz or below | `0x00` | none | none | none | no filter selected |

Consequences:

- The controller's LPF driver U201 has an 18-pin ULN2803 in the schematic but a 16-pin footprint on the PCB (confirmed in the release README and the gerbers). O1 and O2 have no pads, so 160 m and 80 m can't be selected on a board built as released. Options are in [rb2ampcontroller.md](parts/rb2ampcontroller.md#known-pcb-fault-lpf-driver-footprint-read-this-before-building).
- 30 m (10.1 MHz) transmits through the 20 m filter, and 17, 15 and 12 m through the 10 m filter. There are no positions for those bands.
- The 40 m filter is chosen for everything from 6 to 8 MHz. The LPF kit's cutoff isn't published, so whether a channel near 7.5 MHz passes cleanly through it is unknown until the built filter is measured. Change the table in `pa.c` (`handleLPFs`) to the measured cutoffs.
- The controller writes the LPF outputs only while not transmitting, so a band change takes effect at the next receive period.

## Controller LPF header to ULPF

| | RB2AMPController J201 | QRP Labs ULPF |
|---|---|---|
| Drive | ULN2803 Darlington outputs sink to ground when on (500 mA per channel, 50 V, per TI datasheet) | Relay energises when its line is pulled low |
| Supply on the header | Pin 1 = +12 V; driver clamp diodes (COM) tie to +12 V | Coils are 5 V, 28 mA, one end on +5 V |
| Positions | 6 driven outputs as built (4 used by codes, 2 spare) | 5 filters |

The drive sense matches: an active driver output pulls the ULPF relay line low and energises it. Wire it this way:

- Feed the ULPF +5 V from a separate 5 V supply, not from J201 pin 1 (+12 V would overdrive the 5 V coils).
- Connect the ULPF ground to J201 pin 10.
- Connect each ULPF relay line to the J201 output for its band.
- The ULN clamp diodes return to +12 V. With the coils on +5 V they never conduct; the ULPF's own 1N4148s across each coil absorb the switch-off spike.

Not found: the ULPF 2x5 control header pinout. The Rev 5 manual shows it only in images, and the image file failed to load. Trace it on the board or from the manual's figures before wiring.

## Controller TX line to Easy TR switch

| | RB2AMPController J202 "TX" | Easy TR X1 |
|---|---|---|
| Signal | Pin 2 = MOSFET drain, 10 k pull-up to +12 V; pulled to ground while transmitting. Pin 1 GND | Pin 2 K: ground to transmit |
| Supply | | Pin 1 = 12 V, pin 4 = G |

Wire J202 pin 2 to Easy TR X1 pin 2 and J202 pin 1 to X1 pin 4. Leave X1 pin 3 (bypass) open. The controller turns the TX line on 15 ms before bias and off 15 ms after, so the relay is set before RF arrives.

## Controller bias line to linear /TX

| | RB2AMPController J205 "BIAS" | QRP Labs 10 W linear |
|---|---|---|
| Signal | Pin 2 = MOSFET drain, 10 k pull-up to +12 V; pulled to ground while bias is on. Pin 1 GND | /TX: "driven to Ground to switch on the bias" |

The sense matches. Not found in text: the linear's /TX input circuit and its maximum idle voltage. It is only in the schematic image in the assembly manual. Before connecting, measure the /TX pad on the built amplifier with nothing attached and check the manual's schematic that 12 V through 10 k is safe there.

## SWR bridge to controller ADC

| | Kits and Parts bridge | RB2AMPController J209 Ufwd / J212 Urev |
|---|---|---|
| Output | Diode-detected DC from 1N5711s, set by 50 k trimmers R3/R4; volts per watt not published | 20 k series, 10 k to ground (divide by 3), Schottky clamps, to ADC0/ADC1 |
| Connector | J1 meter jack; pinout not stated (V1.4 manual and schematic read; no V1.5 documents exist on the site) | Pin 2 signal, pin 1 GND |

The controller sends raw 12-bit readings. `pa.c` converts them with a 3.3 V reference and watts = V² / 0.018139, where V is the voltage at the ADC pin. The board's actual reference is an LM4040 at 3.0 V, so the program reads the pin voltage 10% high and the power 21% high, before any bridge error.

Calibrate as one chain: transmit a known power into the 20 W dummy load (read with the load's own detector, P = Vpk² / 100), then turn the bridge trimmers R3/R4 until the power shown in the SDR program matches. The controller's 30 k input loads the bridge's high-impedance outputs, so calibrate with the controller connected. If the trimmers don't reach, change `bridge_volt` in `pa.c`.

The controller also has J203 "Current" (to ADC2) and J206 "Voltage Check" inputs, but its firmware does not read them.

## ATU-100 relay lines for an Arduino

The 7x7 board has 15 relays, each switched low-side by its own 2N7002 with the gate straight on a PIC16F1938 pin. To drive it from an Arduino, leave the PIC out and connect 15 Arduino outputs to those gate lines (the PIC footprint pads), plus ground. A logic high turns a relay on.

| Relay | Element | Transistor | Firmware name | PIC16F1938 pin |
|---|---|---|---|---|
| S1 | L1 0.05 µH | Q1 | Ind_005 | RB3, pin 24 |
| S2 | L2 0.1 µH | Q2 | Ind_011 | RA2, pin 4 |
| S3 | L3 0.22 µH | Q3 | Ind_022 | RB4, pin 25 |
| S4 | L4 0.45 µH | Q4 | Ind_045 | RA3, pin 5 |
| S5 | L5 1 µH | Q5 | Ind_1 | RB5, pin 26 |
| S6 | L6 2.2 µH | Q12 | Ind_22 | RA5, pin 7 |
| S7 | L7 4.4 µH | Q13 | Ind_45 | RA4, pin 6 |
| S8 | C bank input/output switch | Q14 | Cap_sw | RC0, pin 11 |
| S9 | C1 10 pF | Q6 | Cap_10 | RC7, pin 18 |
| S10 | C2 22 pF | Q7 | Cap_22 | RC3, pin 14 |
| S11 | C3 47 pF | Q8 | Cap_47 | RC6, pin 17 |
| S12 | C4 100 pF | Q9 | Cap_100 | RC2, pin 13 |
| S13 | C5 220 pF | Q10 | Cap_220 | RC5, pin 16 |
| S14 | C6 470 pF | Q11 | Cap_470 | RC1, pin 12 |
| S15 | C7 1000 pF | Q15 | Cap_1000 | RC4, pin 15 |

Other PIC lines: FWD detector RA1/AN1 (pin 3), RVS detector RA0/AN0 (pin 2), Tx_req RA7, /Tx_req RA6, tune button RB0, BYP/AUTO RB1/RB2, programming RB6/RB7. Pin map read from the schematic and confirmed in firmware V3.2 `pic_init.h`.

Electrical limits for the Arduino side:

- Relay coils: 12 V, 30 mA each (HK4100F datasheet). All 15 on is 450 mA from the 12 V supply, above the manual's 400 mA board maximum, though a real L network never closes every relay.
- Gate drive: the 2N7002 threshold is 1.0-2.5 V and on-resistance is at most 3 ohm at 4.5 V (onsemi 2N7002E). A 5 V Arduino (Uno, Nano) gives full drive. A 3.3 V board is above threshold, but the datasheet gives no on-resistance at 3.3 V, so use a 5 V board.
- Settling: relays operate within 6 ms and release within 4 ms; the original firmware waits 15 ms (EEPROM cell 03) after switching before measuring.
- Detector inputs: the original design keeps FWD and RVS at or below 4.096 V for the PIC. A 5 V Arduino's default ADC range covers that.
- Inductor sense: the firmware has an `L_invert` setting for boards whose inductor relays work the other way round. Check with an ohmmeter which relay state puts each inductor in circuit before writing the Arduino code.
- Pin count (general knowledge, not from the ATU sources): an Uno or Nano has 18 digital-capable pins once D0/D1 are left for USB serial, enough for 15 relays plus the two detector inputs on analog pins.
- Gates at reset: no gate pull-down resistors are drawn on the schematic. With the PIC removed, the gates float while the Arduino resets or is unplugged, and relays may click at random. Fit a pull-down (for example 100 k) on each gate line if that matters.
