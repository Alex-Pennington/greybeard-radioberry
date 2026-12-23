# QRP Labs Ultimate relay-switched LPF board

Plug-in board that holds the QRP Labs LPF kits and switches between them with relays.

- Shop: [shop.qrp-labs.com/ULPF](https://shop.qrp-labs.com/ULPF), $16
- Product page: [qrp-labs.com/ultimatelpf](http://qrp-labs.com/ultimatelpf)
- Assembly manual for PCB Rev 5: [assembly_ulpf2.pdf](https://qrp-labs.com/images/ultimatelpf/assembly_ulpf2.pdf) (v8, 06-Jan-2022). Check the revision printed on your PCB; older revisions have their own manuals on the product page.
- Relay driver add-on (for 3.3 V logic): [qrp-labs.com/ultimatelpf/relaydriver.html](https://qrp-labs.com/ultimatelpf/relaydriver.html)

## License

No license stated; QRP Labs pages carry copyright notices. **Link only.**

## Key facts read from the manual (Rev 5)

| Item | Value |
|---|---|
| Filter positions | **5** (relays RL1-RL5, ten 4-way sockets for five LPF kits). The README's "6 filter slots" is wrong. In an Ultimate3 transceiver the sixth filter ("band 0") sits on the Ultimate3 main board, not on this board |
| Relays | 5 V coils, 28 mA each, 1N4148 across each coil |
| Drive sense | One coil end is on +5 V; pull the other end **low** to energise. A de-energised relay shorts that filter's input and output to ground |
| Relay part | Parts list and text disagree (TX2-5V vs RX2-5V); either is a 5 V DPDT |
| Control header | 2x5 header; its pin names appear only in images, not in the manual text. Not found in text form |
| Power rating | Not stated for the board |

## Relay driver add-on

The add-on uses a BC547 transistor and 1 k base resistor per line. It inverts, so a 3.3 V logic high energises a relay. We do not need it: the RB2AMPController's ULN2803 outputs already sink current (active low), which is the drive the ULPF expects.

## Where it sits in the RF chain

After the 10 W linear, before the SWR bridge. It must be fed +5 V for the relay coils from somewhere other than the controller's LPF header, which carries +12 V on pin 1. See [interfaces.md](../interfaces.md#controller-lpf-header-to-ulpf).

## Fit with what we have

Six LPF kits (160, 80, 60, 40, 20, 10 m) are in the cart, but the board takes five. One band has to be left out or a second board added.
