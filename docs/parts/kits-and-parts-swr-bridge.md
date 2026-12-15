# Kits and Parts Universal SWR bridge V1.5

Directional coupler with two diode detectors; gives DC voltages for forward and reflected power.

- Product page: [kitsandparts.com/bridge1.5.php](https://kitsandparts.com/bridge1.5.php) (price not shown on the page)
- V1.4 manual: [Manual_SWR_Bridge_14.pdf](https://kitsandparts.com/Manual_SWR_Bridge_14.pdf)
- V1.4 schematic: [bridge1.4_sch.png](https://kitsandparts.com/minikits/bridge1.4_sch.png)

No V1.5 manual or schematic was found on the site; the V1.4 documents are the closest.

## License

No license stated. **Link only.**

## Key facts read from the sources

| Item | Value |
|---|---|
| Range | 1.8-30 MHz |
| Power | 5 W full scale; 100 W intermittent |
| Detectors | 1N5711 Schottky diodes |
| Transformers | FT50-43 cores, 10 and 12 turns |
| Terminations | R1, R2 51 ohm |
| Output adjust | R3, R4 50 k trimmers |
| Meter connection | J1. Its pinout is not stated in the text |
| Volts out versus power | Not stated |

## Where it sits in the RF chain

After the Ultimate LPF board, before the T/R switch, so it sees the filtered signal. Its two DC outputs go to the RB2AMPController Ufwd and Urev inputs (see [interfaces.md](../interfaces.md#swr-bridge-to-controller-adc)). Because the volts-versus-watts curve isn't published, calibrate it against the 20 W dummy load.
