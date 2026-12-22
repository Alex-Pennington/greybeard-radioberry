# First power, receive only

Station: AAM402 / KY4OLB. Boards: Radioberry 2 + Radioberry Juice beta 2.

Goal: hear WWV through the Radioberry with nothing connected that can transmit. Stop at the first
step that fails.

Checked against upstream [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x) at
`39f6351` (2026-12-02): Juice beta 2 and Radioberry beta 5 schematics, `juice/firmware-extended`
source and the beta 2 Windows setup guide. The x86_64 Linux build was compiled from that commit.
**No step here has been run on real boards yet.** Steps marked † are our own precautions, not
upstream's.

## Rules for this session

- Amp, tuner and T/R switch stay disconnected.
- Antenna goes on **RF-IN** only. Nothing but a 50 ohm load goes on **RF-OUT**.
- The host program has no receive-only mode: any SDR program that connects can key it. Turn off
  TX, VOX and PTT inputs in the SDR program before connecting.
- Remove power and USB before joining or separating the boards. Handle them as ESD-sensitive.

## 1. Inspect (no power)

- [ ] Photograph both sides of both boards.
- [ ] Juice silkscreen revision: ____________ (this list is for beta 2)
- [ ] FPGA marking, the large square chip on the Radioberry: `10CL016...` or `10CL025...`: ____________
- [ ] Find the SMAs. On the beta 5 card, **RF-IN is X401**, nearest the 40-pin header, arrow
      pointing into the board. **RF-OUT is X402**, arrow pointing out. Label them.
- [ ] Juice **J1 must be open** and the regulator VR1 fitted. J1 joins the power input straight to
      the 5 V rail, for boards built without the regulator. If J1 is bridged, 12 V would reach the
      Radioberry's 5 V pins: do not connect 12 V.
- [ ] Meter, unpowered: no short from Juice J5 pin 2 (+5V) or pin 1 (+3V3) to pin 6 (GND).
- [ ] 12 V supply: CN1 pin 1 is positive. Confirm the jack's centre contact goes to pin 1, and the
      plug's polarity, with a meter. The schematic does not show which contact is the centre.

J5 pins used here: 1 = +3V3, 2 and 4 = +5V, 6 = GND.

## 2. Build the host program (Linux, no hardware)

For Debian, Ubuntu or Mint. Windows is in section 7.

```bash
sudo apt install build-essential binutils git usbutils
```

```bash
git clone https://github.com/pa3gsb/Radioberry-2.x.git
```

```bash
cd Radioberry-2.x/juice/firmware-extended
```

Upstream's guides say `juice/firmware`; the files they describe are in `juice/firmware-extended`.

```bash
git checkout 39f6351
```

```bash
make -f linux-Makefile -j2
```

Compiler warnings are expected. Preview the install, then run it:

```bash
bash install-linux.sh --dry-run
```

```bash
sudo bash install-linux.sh
```

- [ ] Installed. It adds a udev rule that frees **every** FTDI `0403:6010` device from the serial
      driver. If this computer has other FT2232 devices, use the script's `--serial` option.
- [ ] Log out and back in (new `radioberry` group).

Set the FPGA type to match the chip marking:

```bash
sudo nano /home/pi/.radioberry/radioberry.props
```

- [ ] `fpga=CL016` or `fpga=CL025`. That path is fixed in the program, whatever your username is.
      The program trusts this setting; it does not detect the chip.

### Decide: public registration

At each start the program sends the computer's MAC address, `call`, `locator` and software versions,
unencrypted, to `www.pa3gsb.nl`, which lists registered radios publicly. (On Linux only if an
interface name contains `eth` or `wlan`.) There is no setting to turn it off.

- [ ] To register: enter `call` and `locator` in the file above.
- [ ] To not register: block the name before the first start. The program should then print
      "not registered" and carry on.

```bash
echo '127.0.0.1 www.pa3gsb.nl' | sudo tee -a /etc/hosts
```

## 3. Juice alone, USB only

No 12 V, no Radioberry attached.

- [ ] Plug in USB-C. LED D5 (USB power) lights.
- [ ] Check the USB description:

```bash
sudo lsusb -v -d 0403:6010 | grep -E 'iProduct|iSerial'
```

- [ ] `iProduct` is `radioberry-juice`. The program opens the board by that name. If it differs, the
      EEPROM was not set up: program it on Windows with FTDI's FT_Prog and upstream's
      `juice/releases/dev/beta2/setup/ft2232h-radiojuice-template.xml`. PA3GSB does this on boards he
      supplies; other sellers may not.
- [ ] Unplug USB.

## 4. Juice alone, 12 V only †

- [ ] Use a current-limited supply if you have one: 12 V, limit about 1 A.
- [ ] Apply 12 V. LED D2 (+5V) lights. Nothing gets hot.
- [ ] J5 pin 2 to pin 6: ______ V (expect 5.0; stop if outside 4.75-5.25)
- [ ] J5 pin 1 to pin 6: ______ V (expect 3.3; stop if outside 3.1-3.5)
- [ ] Remove 12 V. Wait for D2 to go out.

## 5. Join the boards and load the FPGA

- [ ] No power, no USB. Seat the Radioberry on J5: pin 1 to pin 1, all 40 pins, no row or column
      offset.
- [ ] 50 ohm load on RF-OUT if you have one, otherwise leave it open. RF-IN open.
- [ ] Apply 12 V first, then USB (upstream's order). Supply current: ______ A
- [ ] Check for hot parts for one minute. The linear regulators run warm.
- [ ] Start it as your normal user:

```bash
radioberry-juice
```

- [ ] Expect, among other lines: `FPGA ready to receive gateware.`, `FPGA gateware activated.`,
      `Init device succeeded for iq streaming using FT245 protocol.`

"Activated" is not proof that the FPGA loaded: the program does not confirm the FPGA's
configuration-done signal. Received samples in section 6 are the proof.

`AMP Connection failed` or `timed out` is normal. It is looking for the RB2AMPController at
`169.254.19.101`, which is not connected.

| Symptom | Look at |
|---|---|
| `Opening FTDI device did not succeed` | Section 3 name check; `ftdi_sio` still holding the port (replug USB); group membership (log out and in) |
| Crashes right after `loading gateware/...` | Is the board in `lsusb`? The FTDI library crashed like this on a test machine with no USB bus |
| Stops after `Init FPGA gateware upload...` | FPGA not answering: 12 V off, or boards not fully seated |
| `us stream read not complete`, repeating | Wrong `fpga=` setting, or FPGA not loaded |

## 6. First receive: WWV

The program serves openHPSDR protocol 1 on port 1024, UDP and TCP, on every network interface, with
no password. Use it on a trusted LAN only.

Upstream lists piHPSDR, Quisk, PowerSDR, SparkSDR and SDR Console as compatible.

- [ ] TX, VOX and PTT inputs off in the SDR program. One receiver, lowest sample rate offered.
- [ ] Discover and start the radio. It answers as a Hermes-Lite. If it is not found, allow port 1024
      through the firewall.
- [ ] The spectrum moves and shows a noise floor with RF-IN open. Samples are flowing.
- [ ] Connect a receive antenna to **RF-IN**. The noise floor rises. Keep other transmitters on the
      site off: the input has only a 35 MHz low-pass filter and a clamp.
- [ ] Tune WWV in AM: 10 MHz by day, 5 MHz at night; also try 2.5, 15 and 20 MHz. Hear ticks and voice.
- [ ] Frequency error: USB, dial 9.999000 MHz, measure the carrier tone. Tone: ______ Hz.
      (tone - 1000) / 10 = ______ ppm.
- [ ] Run 10 minutes. Dropouts or `us stream` messages: ____________
- [ ] Stop: stop the SDR program first, then Ctrl-C in `radioberry-juice`, then USB, then 12 V.

**Done when** WWV is audible, the ppm figure is written down and 10 minutes run clean.

## 7. Windows instead of Linux

- [ ] Install the FTDI D2XX driver (`FTDI-WINDOWS-README` in `juice/firmware-extended`).
- [ ] Build from `juice/firmware-extended` with `make -f windows-Makefile ARCH=x64`. This includes
      both FPGA images. Set `fpga=` in the `radioberry.props` beside the program.
- [ ] Avoid the prebuilt `juice/releases/dev/beta2/windows` for a CL016 board: it holds one
      unlabelled FPGA image whose size (377,034 bytes) is near the CL025 image (379,469), not the
      CL016 one (263,482).
- [ ] Sections 1 and 3 to 6 apply. In section 3, read the description with FT_Prog. The
      registration block goes in `C:\Windows\System32\drivers\etc\hosts`.

## Results

| Item | Value |
|---|---|
| Date / operator | |
| Host computer and OS | |
| Radioberry revision / FPGA | |
| Juice revision | |
| +5V / +3V3 | |
| Current at 12 V, joined | |
| WWV band heard / ppm | |
| Problems | |

Transmit is a separate checklist. It needs the dummy load, low-pass filters and T/R switch in hand.
