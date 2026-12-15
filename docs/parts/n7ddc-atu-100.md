# N7DDC ATU-100 (extended 7x7 board)

David Fainitski N7DDC's open automatic tuner: a relay-switched L network with seven inductors, seven capacitors and an input/output switch for the capacitor bank. We plan to drive the relays from an Arduino instead of the PIC, so a PC can set L and C over USB serial.

- Project: [Dfinitski/N7DDC-ATU-100-mini-and-extended-boards](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards)
- EXT 7x7 schematic: [Schematic_ATU-100 7x7.pdf](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards/blob/430d02127d270eb1737f2c236349884c6dc51c62/ATU_100_EXT_board/Schematic_ATU-100%207x7.pdf)
- English manual: [ENG_ATU-100_Extended_Board_User_Manual.pdf](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards/blob/430d02127d270eb1737f2c236349884c6dc51c62/ATU_100_EXT_board/ATU_100_EXT_board_User_Manual/ENG_ATU-100_Extended_Board_User_Manual.pdf) (14 pages, 2019-06-08)
- Firmware V3.2 source for PIC16F1938: [1938_EXT_board_sources_V_3.2](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards/blob/430d02127d270eb1737f2c236349884c6dc51c62/ATU_100_EXT_board/FirmWare_PIC16F1938/1938_EXT_board_sources_V_3.2) (pin definitions in `pic_init.h`)
- Gerbers: [ATU_100_EXT_PCB_GERBER.zip](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards/blob/430d02127d270eb1737f2c236349884c6dc51c62/ATU_100_EXT_board/ATU_100_EXT_PCB_GERBER.zip)
- 3D-printed case files: [3D_Print_Housing](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards/blob/430d02127d270eb1737f2c236349884c6dc51c62/3D_Print_Housing)
- The smaller 5x5 "mini" board is in [ATU_100_mini_board](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards/blob/430d02127d270eb1737f2c236349884c6dc51c62/ATU_100_mini_board). Which board the ordered kit is was not recorded; this page covers the 7x7.
- HUIKE HK4100F relay datasheet: [HK4100F PDF](https://atta.szlcsc.com/upload/public/pdf/source/20151106/1457707547808.pdf)
- 2N7002 datasheet (onsemi 2N7002E, the closest variant read): [2n7002e-d.pdf](https://www.onsemi.com/pdf/datasheet/2n7002e-d.pdf)

## License

No LICENSE file in the repository and no license text in the firmware. **Link only.**

## Key facts read from the sources

| Item | Value | Where |
|---|---|---|
| Supply | 10-15 V DC, 400 mA maximum (150-200 mA typical); 78L05 makes 5 V for the PIC; RL201 diode for reverse protection | manual; schematic |
| Power | 100 W through, 150 W measured maximum; minimum tune power 5 W by default (EEPROM cell 05) | manual |
| Range | L up to 8.53 µH in 0.05 µH steps; C up to 1869 pF in 10 pF steps | manual |
| Inductors | L1-L7: 0.05, 0.1, 0.22, 0.45, 1, 2.2, 4.4 µH | schematic |
| Capacitors | C1-C7: 10, 22, 47, 100, 220, 470, 1000 pF silver mica, 500 V | schematic |
| Relays | 15 x HK4100F-DC12V (S1-S15), coils from +12 V. 400 ohm, 30 mA, pick-up 9 V or less, operate 6 ms, release 4 ms, 3 A contacts | schematic; HK4100F datasheet |
| Relay drivers | 15 x 2N7002 N-MOSFETs, low side, gates straight on PIC pins (no gate resistor drawn); 1 µF across each coil, no flyback diode drawn | schematic |
| Relay settle delay | EEPROM cell 03, default 15 ms | manual; firmware |
| SWR sensing | Tandem match T1/T2 on BN43-202 cores (1:10), BAT41 or 1N5711 detectors; FWD to PIC RA1/AN1 (pin 3), RVS to RA0/AN0 (pin 2), each through 34 k and 10 nF | schematic |
| Detector voltage | README: set the tandem match turns so the voltage at the PIC inputs stays at or below 4.096 V (PIC16F1938) | README |
| Control line | Shorter than 250 ms resets; longer starts a tune | manual |

The relay-by-relay pin map (which PIC pin and which transistor drives which L or C) is in [interfaces.md](../interfaces.md#atu-100-relay-lines-for-an-arduino).

## Where it sits in the RF chain

After the T/R switch, before the antenna. Receive also passes through it.
