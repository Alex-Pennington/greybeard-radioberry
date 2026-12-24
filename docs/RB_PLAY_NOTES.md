# Long-duration player: notes from reading the upstream source

Written before `tools/rb_play.py`, whose own page is [RB_PLAY.md](RB_PLAY.md). This page holds only what was
read upstream, and the plan made from it. **Nothing here was run**, on a radio or against the simulated one.

Read at [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x) `39f6351` (`SBC/rpi-4/device_driver`)
and [softerhardware/Hermes-Lite2](https://github.com/softerhardware/Hermes-Lite2) `a27ff0d` (`gateware/rtl`).
That gateware source is version 73.3. The board reports 73.4, whose source was not found, so confirm
the gateware points on the real radio.

## Found in the source

- **Receive and transmit share one clock.** Both run from `clk_ad9866`, 76.8 MHz. Receive divides by
  5 x 40 x 8 = 1600 (`radio.v`, `receiver_nco.v`), transmit by 200 x 8 = 1600 (`radio.v`), each giving
  48 kHz. One 126-sample packet sent per packet received holds the pace.
- **The only useful transmit buffer is in the FPGA:** 16384 bytes, 4096 samples, 85 ms
  (`radioberry_core.v`, `fifos.v`). The driver writes with no flow control (`write_iq_sample`), so the
  host program's own 4800-sample buffer drains at once.
- **Overfilling is costly.** When the FPGA buffer fills, it drops samples until it is down to 1024.
- **Key-up holds samples for 20 ms** to fill the buffer (`PRETX`, `tx_buffer_latency`). An empty buffer
  repeats the last sample, and after 12 ms the transmitter turns off (`ptt_hang_time`).
  `CHARACTERIZATION.md` says the radio stays keyed if the client dies. The source suggests the carrier
  drops, which is unproven. Keep the cutoff.
- **The key command can arrive up to 100 ms late on a repeat key-up.** The host program skips registers
  that did not change and then relies on its 0.1 s timer. The gateware discards samples until then.
- **Unkeying straight after the last sample loses the samples still buffered.**
- **Received samples can be lost without a sequence gap**, because the host program numbers packets after
  reading them. A pace that only counts packets then runs slow.
- **After an FPGA reset, restart the host program as well as the driver.** It does not resend registers
  it believes are already set, including drive.

## Design as planned then, not tested

- Key with about 0.15 s of zeros, add about 40 ms of zeros in one burst, play the file, then key about
  0.1 s of zeros before unkeying. This gives a planned buffer of about 59 ms.
- Track the buffer level from received samples. Count an underrun when it reaches zero.
- Compare the received count with the Pi's clock once a second to find silent loss.
- Fork the cutoff process before starting any reader thread. Make its pipe non-blocking, so that a stopped
  cutoff process cannot block the player while keyed.
- Handle SIGHUP like SIGTERM, for a dropped SSH session.
