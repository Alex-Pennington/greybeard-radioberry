# QRP Labs 10 W HF linear amplifier

- Shop: [shop.qrp-labs.com/linear](https://shop.qrp-labs.com/linear), $26
- Product page: [qrp-labs.com/linear](http://qrp-labs.com/linear)
- Assembly manual for PCB Rev 3: [PA_Assembly_200.pdf](https://qrp-labs.com/images/linear/PA_Assembly_200.pdf) (rev 2.00, 13-Dec-2023; includes the circuit diagram). PCB Rev 2: [PA_Assembly_1.04.pdf](https://qrp-labs.com/images/linear/PA_Assembly_1.04.pdf). Check the revision printed on the PCB.

## License

No license stated. **Link only.**

## Key facts read from the manual

| Item | Value |
|---|---|
| Frequency | 1.8-30 MHz |
| Gain | 26-28 dB |
| Supply | 12-14 V, up to 2.5 A; wires: +12 V and GND |
| Quiescent current | About 250 mA (125 mA per IRF510) |
| Devices | BS170 push-pull driver, two IRF510 finals (tabs insulated from the heatsink) |
| Heatsink | 130 x 28 x 25 mm |
| RF connections | Pads marked IN, OUT and GND |
| /TX | "Active Low input: it should be driven to Ground to switch on the bias." |
| Harmonics | A low-pass filter is required after it |
| Reported output | 20 W at +15 dBm drive and 13.8 V (KB1GMX); about 4 W at 12 V with +10 dBm drive (WD9HNU). The drive needed for exactly 10 W is not stated |

## What the manual text does not say

The /TX input circuit (pull-up, maximum voltage when idle) is only in the schematic image, which I could not read as text. The RB2AMPController bias output idles at +12 V through 10 k. Before connecting them, measure the voltage on the built amplifier's /TX pad with nothing connected, and check against the schematic in the manual that the input can sit at 12 V.

## Where it sits in the RF chain

Radioberry TX SMA, then this amplifier, then the Ultimate LPF board. Bias is switched by the RB2AMPController (see [interfaces.md](../interfaces.md#controller-bias-line-to-linear-tx)).
