# Amp and filter controller for the Radioberry station

Arduino Nano code, the Pi-side link and the wiring sheet. AAM402 / KY4OLB.

Tested only in simulation. Nothing has been run on a real Nano, Pi or amp.

- `wiring/amp-controller-wiring.pdf`: wiring, parts, bench checks in order, light codes
- `amp_controller/`: open `amp_controller.ino` in the Arduino IDE. All settings are in `config.h`.
- `pi/`: the change to the Radioberry program on the Pi 4
- `test/`: run `test/run.sh` for all of them; what it needs is at the top

One driver chip, a TBD62083APG or ULN2803A, does the switching. Its input pins 9 and 8 to 1 line up with the
Nano's GND and D2 to D9, so it solders in right beside the Nano on a 50 x 70 mm perfboard. The fan runs from 12 V.
**Load this sketch before connecting any load.** An earlier version for a relay board used the opposite polarity.

It replaces the RB2AMPController. The filter board holds five filters, so the 160 m kit is left out
(Alex, 2026-12-23) and the controller refuses to transmit on 160 m.

## Pi side

The stock program sends nothing to an amp controller, so it needs this small change.
It was made against pa3gsb/Radioberry-2.x commit 39f6351. From `SBC/rpi-4/device_driver/firmware`:

    cp PATH/TO/pi/ampctl.h .
    patch -p1 < PATH/TO/pi/radioberry-ampctl.patch
    make

Find the Nano with `ls /dev/serial/by-path/`. Use that name, not `ttyUSB0`: the tuner's Nano is on USB too
and the numbers can swap. Then set it wherever the program is started:

    RB_AMP_PORT=/dev/serial/by-path/THE-NANO

Without `RB_AMP_PORT` the program behaves as before. Live status is in `/dev/shm/rb_amp_status`.

## Limits

- The Pi link follows the SDR program's transmit bit and transmit frequency. It cannot see RF.
- The amp turns off 0.5 s after the SDR program goes silent, or 0.25 s after the Pi program does.
- A fault takes the amp's bias and the T/R switch off. It does not stop the Radioberry sending drive; unkey to clear it.
- The heatsink cutoff, SWR trip and filter ranges are starting values, not measured ones.
