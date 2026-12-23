# Pacific Antenna (QRP Kits) Easy TR Switch

Relay T/R switch: routes the antenna to the transmitter when keyed (or when it senses RF) and to the receiver otherwise.

- Product page: [qrpkits.com/eztrswitch.html](https://qrpkits.com/eztrswitch.html), $20
- Manual: [EasyTRSW3_20171212.pdf](https://qrpkits.com/files/EasyTRSW3_20171212.pdf)

## License

"Copyright © 2001-2026 Pacific Antenna/QRP Kits, All rights Reserved." **Link only.**

## Key facts read from the sources

| Item | Value | Where |
|---|---|---|
| Power through | 125 W into a matched load (the product page says 150 W) | manual; page |
| Supply | 12 V | manual |
| Relay | Axicom V23105, 12 V coil | manual |
| Control header X1 | 1 = V+ (12 V), 2 = K (key: ground to transmit), 3 = B (bypass: ground disables the switch), 4 = G (ground) | manual |
| RF sense | Switches on RF alone at about 50 mW (the page says 100 mW); C1 sets the sensitivity | manual; page |
| Extras | Spare (Aux) relay contact set; pads for BNC connectors | manual |

## Where it sits in the RF chain

After the SWR bridge, before the tuner. TX side from the bridge, RX side to the Radioberry RX SMA, antenna side to the tuner. Keyed from the RB2AMPController TX line (see [interfaces.md](../interfaces.md#controller-tx-line-to-easy-tr-switch)) so it does not rely on RF sensing.
