# First receive on a Raspberry Pi 4

> Since 2026-12-23 the Pi starts the ALE scan at boot. Before using the radio for anything else, run
> `tools/ale/run_ale.sh stop` (see `tools/ale/README.md`). The driver is already loaded.

Station: AAM402 / KY4OLB. Decided 2026-12-23. This replaces tasks 4-5 of [AGENT_PLAN.md](AGENT_PLAN.md)
and bench stages B-D of [FIRST_POWER.md](FIRST_POWER.md). The working rules there still apply: the
agent does the keyboard work, Alex does the physical work, nothing transmits, stop at the first
mismatch.

**Why the change.** This Juice has no 12 V regulator (VR1) fitted and carries a hand repair. A Pi 4
powers the Radioberry through the 40-pin header it was designed for.

Checked by reading upstream [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x) at
`39f6351`, folder `SBC/rpi-4`. Upstream marks that folder deprecated, bug fixes only, and recommends
the Pi 5. **Nothing here has been run on real boards yet.**

## Choices

| Item | Choice | Reason |
|---|---|---|
| Card image | Raspberry Pi OS Lite 64-bit, Bookworm, 2026-12-20 | Driver 4.02 needs kernel 6.4 or later and was last changed in April 2025, when Bookworm was current |
| Install | Build driver and program by hand from `39f6351` | Upstream's script enables a service that starts at boot |
| Registration | Call removed before building | Alex: never send it. It would fire on `eth0` one minute after each start |
| Start at boot | Nothing. Overlay loaded at run time with `dtoverlay` | The radio is live only while in use |
| Client | `tools/rb_rx.py`, run on the Pi against `127.0.0.1` | It cannot transmit |

## Steps

| # | Alex | Agent | Pass |
|---|---|---|---|
| 1 | Put the Pi's SD card in a reader on saga | Identify the card, write the image, add an SSH key | Written image verified |
| 2 | Card in the Pi, network cable in, power on. **Radioberry not attached** | Find the Pi, log in, build driver and program, run the client tests | Driver builds; tests pass |
| 3 | Pi power off. Seat the Radioberry, pin 1 to pin 1. RF-IN open, RF-OUT on 50 ohms or open. Power on | Load the 10CL025 image and the driver, read the kernel log | Kernel log: `gateware upload and activation succeeded` |
| 4 | Feel for hot parts for one minute | Start the program; record 60 s | Samples vary; reported FPGA type matches |
| 5 | Receive antenna on RF-IN | AGENT_PLAN task 6 | WWV confirmed, ppm recorded |
| 6 | Nothing | Stop the program and leave the Pi running (Alex, 2026-12-23: run it like a dev station) | Results pushed |

## Notes for the agent

- **FPGA type: 10CL025**, found on 2026-12-23. The 10CL016 image failed with `conf done is low`; the
  10CL025 image loaded. The marking is under a heat sink, and upstream's parts lists say 10CL016.
- After a load, the gateware reports its own type (1 = CL016, 2 = CL025) and version.
- The driver creates `/dev/radioberry` even when the load failed. The device file is not proof.
- **Sequence numbers prove less here than on the Juice.** The Pi program numbers packets itself, so
  they show loss between program and client only. Also check `measured_rate` in the sidecar against
  the nominal rate. That catches steady loss, not a single lost block.
- The program does not pass on the ADC overload flag, so `adc_overload_packets` stays 0. Use
  `clipped_samples`.
- Reboot the Pi rather than unloading the driver.
- The program listens on port 1024, UDP and TCP, with no password, and any client can key the radio.

## Progress

- 2026-12-23: steps 1 and 2 done. Pi 4 Model B Rev 1.1, 1 GB, Bookworm, kernel 6.12.119. Driver 4.02 and
  the program built with nothing extra to install; `python3-numpy` added for the client. The 10CL016
  image is in `/lib/firmware`. Sources and builds are in `~/rb` and `~/tools` on the Pi.
- 2026-12-23: steps 3 and 4 done, gate G3 passed. Gateware 73.4. RF-IN open, 10 MHz, 48 kHz, gain 20 dB:
  60 s with no gaps and no clipping, -101.5 dBFS in the full band (-148 dBFS/Hz). Changing the gain
  moves the noise: -106.0 dBFS at -12 dB, -81.9 dBFS at 48 dB. The Pi reported no undervoltage.

| Recording | Rate measured by the clock |
|---|---|
| 5 s | 48,095 |
| 60 s | 48,006 |

The excess is samples already waiting when the stream starts, so it shrinks with length.

- 2026-12-23: steps 5 and 6 done. **WWV received on 10 MHz**, 10:34 to 10:48 UTC, antenna on RF-IN.

### Results

| Item | Value |
|---|---|
| Station check, 10 MHz | 1000 Hz tick once a second on the UTC second, 100 Hz time code, 600 Hz tone |
| Other bands, 10 s each | 5 MHz: weak carrier at the right frequency, no tick found, station not confirmed. 2.5, 15 and 20 MHz: nothing |
| Frequency error | +0.68 Hz at 10 MHz over 10 minutes: 0.07 ppm, radio slightly slow. 5 MHz carrier: +0.23 Hz, 0.05 ppm |
| Noise with antenna | -88.3 dBFS in 48 kHz at 10 MHz, 13 dB above the open input; no clipping at 20 dB gain |
| 10-minute run | 28,800,072 samples, no sequence gaps, measured rate 48,000.3 |
| Lost samples | None seen. The WWV tick stayed within 0.5 ms for all 10 minutes; one lost block of 63 samples would move it 1.3 ms |
| Recordings | On the Pi's card in `~/rec`, not in git |

- **The spectrum is mirrored.** A signal above the tuned frequency appears below centre. Use I - jQ.
  Checked by tuning 1 kHz above and 3 kHz below the station.
- A strong 120 Hz tone sits on the 10 MHz signal. Source not found; it was not clear on 5 MHz.

### Starting a session on the Pi

```
cd ~/rb/device_driver/driver && sudo dtoverlay -d . radioberry && sudo insmod radioberry.ko
sudo chown root:rayven /dev/radioberry && sudo chmod 660 /dev/radioberry
~/rb/device_driver/firmware/radioberry
```
