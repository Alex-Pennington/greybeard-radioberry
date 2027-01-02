# Documentation

| Page | What it covers |
|---|---|
| [interfaces.md](interfaces.md) | Wiring between the parts: Juice to controller protocol, LPF codes, LPF header, T/R keying, bias, SWR bridge, ATU-100 relay lines |
| [RB_PLAY.md](RB_PLAY.md) | Playing prepared files of up to one hour into a dummy load: use, limits, minimum hardware, first steps. Has keyed the real radio into a dummy load at drive 0 and peak 0.1, for up to 50 s; the rest is simulated |
| [RB_PLAY_NOTES.md](RB_PLAY_NOTES.md) | What the player rests on: notes from reading the upstream source, nothing run |
| [RX_RECORD.md](RX_RECORD.md) | Continuous I/Q and audio recorder, `tools/rx_record.py`: use, file format, disk use, first steps |
| [../amp-controller/README.md](../amp-controller/README.md) | Our Arduino amp and filter controller, which replaces the RB2AMPController |
| [SDRPLAY.md](SDRPLAY.md) | SDRplay receiver as a source for the recorder: use, losses, filter, minimum hardware, first steps |
| [BENCH_99.md](BENCH_99.md) | Bench test of 99 modem modes over a cable to an SDRplay: wiring, what to measure first, commands, what counts as a pass. Simulated only so far |
| [HOURS_99.md](HOURS_99.md) | One unbroken hour of data in each of the 99 modes: signals, commands, how it goes on after a stop, time and space |
| [SELF_RECORD.md](SELF_RECORD.md) | Trial plan: the Radioberry records its own transmission, without the SDRplay. Runs, pass rules, what it cannot prove, restore plan. Runs 1 to 4 passed, 2 and 3 only after a correction of the player |
| [SELF_SERIES.md](SELF_SERIES.md) | The rest of the 99 hours, sent and recorded by the Radioberry alone, one after another: start, pause, stop, what to do after a stop. Simulated only so far |
| [sources.md](sources.md) | Every source used, with commit or read date and license |
| [parts/radioberry.md](parts/radioberry.md) | Radioberry 2.x radio board |
| [parts/radioberry-juice.md](parts/radioberry-juice.md) | Radioberry Juice USB carrier and host software |
| [parts/rb2ampcontroller.md](parts/rb2ampcontroller.md) | Amplifier and filter controller, including a PCB fault |
| [parts/qrp-labs-10w-linear.md](parts/qrp-labs-10w-linear.md) | QRP Labs 10 W linear |
| [parts/qrp-labs-ulpf.md](parts/qrp-labs-ulpf.md) | QRP Labs Ultimate relay-switched LPF board |
| [parts/qrp-labs-lpf-kit.md](parts/qrp-labs-lpf-kit.md) | QRP Labs LPF kits |
| [parts/kits-and-parts-swr-bridge.md](parts/kits-and-parts-swr-bridge.md) | Kits and Parts SWR bridge V1.5 |
| [parts/easy-tr-switch.md](parts/easy-tr-switch.md) | Pacific Antenna Easy TR Switch |
| [parts/n7ddc-atu-100.md](parts/n7ddc-atu-100.md) | N7DDC ATU-100 tuner |
| [parts/qrp-labs-dummy-load.md](parts/qrp-labs-dummy-load.md) | QRP Labs 20 W dummy load |

All upstream material is linked, not copied: none of it carries a license that allows redistribution.
