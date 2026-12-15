# QRP Labs LPF kit

One 7-pole low-pass filter per band, plugging into the Ultimate LPF board.

- Shop: [shop.qrp-labs.com/LPF](https://shop.qrp-labs.com/LPF), $4.60 each
- Product page: [qrp-labs.com/lpfkit](http://qrp-labs.com/lpfkit)
- Assembly manual: [assembly_LT.pdf](https://qrp-labs.com/images/lpfkit/assembly_LT.pdf)

## License

No license stated. **Link only.**

## Key facts read from the sources

- Rated "at least 10W". Design from W3NQN as published by G-QRP.
- Four-pin plug-in board.
- Cutoff frequencies are **not published**. Measure each built filter (sweep into 50 ohms) and use the measured cutoffs to set the Juice filter-switch points.

## Component values (from the assembly manual)

| Band | C1, C4 | C2, C3 | L1, L3 | L2 | Core |
|---|---|---|---|---|---|
| 160 m | 820 pF | 2200 pF | 30 turns, 4.44 µH | 34 turns, 5.61 µH | T50-2 |
| 80 m | 470 pF | 1200 pF | 25 turns | 27 turns | T37-2 |
| 60 m | 680 pF | 1200 pF | 23 turns | 24 turns | T37-2 |
| 40 m | 270 pF | 680 pF | 21 turns, 1.38 µH | 24 turns, 1.70 µH | T37-6 |
| 20 m | 180 pF | 390 pF | 16 turns | 17 turns | T37-6 |
| 10 m | 56 pF | 150 pF | 10 turns | 11 turns | T37-6 |

## Where it sits in the RF chain

On the Ultimate LPF board, between the 10 W linear and the SWR bridge.
