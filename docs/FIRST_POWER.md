# First power, receive only

Station: AAM402 / KY4OLB. Boards: Radioberry 2 + Radioberry Juice beta 2.

> **2026-12-23:** stages B-D are replaced by [PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md): the station's
> Juice has no 12 V regulator, so the Radioberry goes on a Raspberry Pi 4.

Goal: hear WWV through the Radioberry with nothing connected that can transmit.

**Who does what.** Alex does the physical steps and reads out the results. The agent does everything
at the keyboard, on the computer the Juice plugs into, and records the results. Each stage ends in a
hand-off. Either one stops at the first thing that does not match.

Checked against upstream [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x) at
`39f6351` (2026-12-02): Juice beta 2 and Radioberry beta 5 schematics, `juice/firmware-extended`
source and the beta 2 Windows setup guide. The x86_64 Linux build was compiled from that commit.
**No step here has been run on real boards yet.** Steps marked † are our own precautions, not
upstream's.

## Alex: bench steps

Rules: amp, tuner and T/R switch stay disconnected. Antenna on **RF-IN** only. Power and USB off
before joining or separating the boards.

### A. Inspect, no power

- [ ] Photograph both sides of both boards.
- [ ] Read the big square chip on the Radioberry: `10CL016` or `10CL025`.
- [ ] Read the revision on the Juice silkscreen (this list is for beta 2).
- [ ] Juice jumper **J1 is open** and regulator VR1 is fitted. If J1 is bridged, 12 V would reach the
      Radioberry's 5 V pins: **do not connect 12 V**.
- [ ] Label the SMAs. On the beta 5 card RF-IN (X401) is nearest the 40-pin header, arrow into the
      board. RF-OUT (X402) has the arrow out.
- [ ] Meter on Juice J5: no short from pin 2 (+5V) or pin 1 (+3V3) to pin 6 (GND).
- [ ] Meter on the 12 V plug and jack: positive goes to CN1 pin 1. The schematic does not show which
      contact is the centre.

**Tell the agent:** chip marking, Juice revision, J1 open or bridged. Send the photos.

### B. Juice alone, USB only

Wait for the agent to say the software is installed. No 12 V, Radioberry not attached.

- [ ] Plug in USB-C. LED D5 lights.

**Tell the agent:** plugged in. It checks the board's USB name, then tells you to unplug.

### C. Juice alone, 12 V only †

**On hold for the station's board (2026-12-23): VR1 is not fitted, so this stage does not apply. See
Results.**

- [ ] 12 V supply, current limit about 1 A if it has one. USB unplugged.
- [ ] Apply 12 V. LED D2 lights. Nothing gets hot.
- [ ] J5 pin 2 to pin 6: 5.0 V expected. Stop outside 4.75-5.25.
- [ ] J5 pin 1 to pin 6: 3.3 V expected. Stop outside 3.1-3.5.
- [ ] Remove 12 V. Wait for D2 to go out.

**Tell the agent:** both voltages.

### D. Join the boards

- [ ] No power, no USB. Seat the Radioberry on J5, pin 1 to pin 1, no row or column offset.
- [ ] RF-IN open. 50 ohm load on RF-OUT if you have one, otherwise open.
- [ ] Apply 12 V, then plug in USB (upstream's order).
- [ ] Feel for hot parts for one minute. The linear regulators run warm.

**Tell the agent:** powered, and the supply current. It loads the FPGA and looks for samples.

### E. Antenna

- [ ] When the agent says samples are flowing, connect the receive antenna to **RF-IN**. Keep other
      transmitters on the site off: the input has only a 35 MHz low-pass filter and a clamp.

The agent tunes WWV and reports the signal. At the end it stops the software, then you pull USB, then
12 V.

## Agent: keyboard steps

Work on the computer the Juice plugs into. Confirm with Alex before changing anything outside the
build folder on a machine that has another job.

### Before stage B

1. Record OS, architecture and other `0403:6010` devices (`lsusb`). The installer's udev rule frees
   **every** such device from the serial driver; if there are others, use its `--serial` option.
2. Install `build-essential binutils git usbutils`. Clone upstream and check out `39f6351`. Work in
   `juice/firmware-extended` (upstream's guides say `juice/firmware`).
3. `make -f linux-Makefile -j2`. Compiler warnings are expected.
4. `bash install-linux.sh --dry-run`, read the plan, then `sudo bash install-linux.sh`. The new
   `radioberry` group needs a fresh login.
5. Set `fpga=CL016` or `fpga=CL025` in `/home/pi/.radioberry/radioberry.props`, from Alex's reading of
   the chip. The path is fixed whatever the username. The program does not detect the chip.
6. **Registration, Alex's decision.** Each start posts the computer's MAC address, `call`, `locator`
   and versions, unencrypted, to `www.pa3gsb.nl`, which lists radios publicly (on Linux only if an
   interface name contains `eth` or `wlan`). There is no off switch. Until Alex says to register,
   block it before the first start with `127.0.0.1 www.pa3gsb.nl` in `/etc/hosts`; the program should
   then print "not registered" and carry on.
7. The program serves openHPSDR protocol 1 on port 1024, UDP and TCP, on every interface, with no
   password. Check that only the trusted LAN can reach it.

### Stage B: USB name

`sudo lsusb -v -d 0403:6010 | grep -E 'iProduct|iSerial'` must show `radioberry-juice`; the program
opens the board by that name. If it differs, the EEPROM was not set up: it needs FTDI's FT_Prog on
Windows with upstream's `juice/releases/dev/beta2/setup/ft2232h-radiojuice-template.xml`.

### Stage D: load the FPGA

Run `radioberry-juice` as the normal user. Expect `FPGA ready to receive gateware.`,
`FPGA gateware activated.` and `Init device succeeded for iq streaming using FT245 protocol.`

"Activated" is not proof: the program does not confirm the FPGA's configuration-done signal. Received
samples are the proof. `AMP Connection failed` or `timed out` is normal with no RB2AMPController.

| Symptom | Look at |
|---|---|
| `Opening FTDI device did not succeed` | USB name; `ftdi_sio` still holding the port (ask Alex to replug); group membership |
| Crashes right after `loading gateware/...` | Is the board in `lsusb`? The FTDI library crashed like this on a test machine with no USB bus |
| Stops after `Init FPGA gateware upload...` | FPGA not answering. Ask Alex: is D2 lit, are the boards fully seated? |
| `us stream read not complete`, repeating | Wrong `fpga=` setting, or FPGA not loaded |

### Stages D and E: receive

1. The host program has no receive-only mode, and any client can key it. Use a receive-only client,
   or turn off TX, VOX and PTT inputs first.
2. Discover the radio (it answers as a Hermes-Lite), start one receiver at the lowest rate. With RF-IN
   open, samples must arrive and vary.
3. After Alex connects the antenna: noise floor rises. Look for WWV on 2.5, 5, 10, 15 and 20 MHz.
4. Measure the carrier's offset from nominal: ppm = offset in Hz / frequency in MHz.
5. Run 10 minutes; count dropouts and `us stream` messages.
6. Stop the client, then Ctrl-C the host program, then tell Alex to pull USB and 12 V.
7. Fill in the results and commit them.

**Done when** WWV is received, the ppm figure is recorded and 10 minutes run clean.

### If the computer runs Windows

FTDI D2XX driver per `FTDI-WINDOWS-README`; `make -f windows-Makefile ARCH=x64`; `fpga=` goes in the
`radioberry.props` beside the program. Do not use the prebuilt `juice/releases/dev/beta2/windows` for a
CL016 board: it holds one unlabelled FPGA image whose size (377,034 bytes) is near the CL025 image
(379,469), not the CL016 one (263,482).

## Results (agent fills in)

| Item | Value |
|---|---|
| Date | started 2026-12-23 |
| Computer and OS | saga: Ubuntu 24.04.5 LTS, kernel 7.0.0-44, x86_64 (`amd64`), 89 GB free |
| Before any change | no FTDI device on USB; port 1024 free (UDP and TCP); no SDR or WWV service running (`sdrplay` installed, inactive) |
| Network interface names | wired is `eno1`; no `eth*` or `wlan*`. Docker's `veth*` names contain `eth`, so registration can still fire while a container runs |
| Host program build | `39f6351` compiles on saga with nothing to install. The installer needs `/usr/sbin` on PATH, or it stops at `groupadd` |
| Radioberry revision / FPGA | 10CL025, by loading: the 10CL016 image was refused, the 10CL025 image loaded. Board revision not read |
| Juice revision / J1 | beta 2; J1 open. **VR1 is not fitted**, nor Q1, R1, R2, R21, R22 or C5, so the 12 V jack cannot make 5 V on this board |
| Juice mod | Solder joins R19 to DB1 pin 5 and R18 to DB1 pin 3. Each pair is already one net in the beta 2 netlist, so it looks like a pad or trace repair; short check still to do |
| Installed on saga | `39f6351` with the registration call removed from our build; `fpga=` left blank, so it refuses to start |
| Receive client | `tools/rb_rx.py`; 13 tests pass; used for the first receive on the Pi 4 |
| +5V / +3V3 | not measured; powered by the Pi |
| Current at 12 V, joined | does not apply |
| WWV band received / ppm | 10 MHz / 0.07 ppm |
| Dropouts in 10 minutes | none |
| Problems | 2026-12-23: gate G1 not passed, VR1 missing. Do not apply 12 V and do not bridge J1. The board needs a regulated 5 V feed; Alex chose a Raspberry Pi 4 instead |

Transmit is a separate checklist. It needs the dummy load, low-pass filters and T/R switch in hand.
