# Agent plan: Radioberry first receive on saga

For a Claude agent running **on saga**, the computer the Juice plugs into. Alex (AAM402 / KY4OLB) is
at the bench. Written 2026-12-23 by a cloud session that could not reach saga, so everything about
saga's current state is yours to check, not to assume.

> **2026-12-23:** the Juice has no 12 V regulator, so first receive moves to a Raspberry Pi 4. Tasks 4
> and 5 are replaced by [PI4_FIRST_RECEIVE.md](PI4_FIRST_RECEIVE.md).

**Goal:** receive WWV through the Radioberry, measure its frequency error, run 10 minutes clean, and
commit the results. Nothing transmits.

Companion: [FIRST_POWER.md](FIRST_POWER.md) has Alex's bench stages A-E, the detailed keyboard steps
and the symptom table. This file has the order, the gates and what "done" means for each task. Part
facts are in [PR 1](https://github.com/Alex-Pennington/greybeard-radioberry/pull/1) (not merged).

## Working rules

1. **You do all keyboard work. Alex does all physical work.** Never hand him a command to run. Ask for
   one physical action at a time, say what he should see, and wait for his answer.
2. **Never ask for 12 V until gate G1 has passed.**
3. **Never transmit.** Never set the MOX bit; never connect a client that can key the radio. The
   Juice host program has no receive-only mode, so the client is the only guard.
4. saga has other jobs (it has run the phoenix-wwv SDRplay chain and pulls gangleri's logs). Look
   before changing anything; stop nothing you did not start.
5. gangleri and its RSP2 are out of scope.
6. Stop at the first result that does not match. Report what you saw; do not work around it.
7. Work on branch `claude/practical-cray-8u1km7`
   ([PR 2](https://github.com/Alex-Pennington/greybeard-radioberry/pull/2)). Commit and push after
   each task. File no issues without Alex's word. Alex merges.
8. Do not copy upstream files into this repo: upstream has no LICENSE file. Link to them.

## Gates

| Gate | Needs | Unlocks |
|---|---|---|
| G0 | Alex approves the list of changes to saga (task 2) | Installing anything |
| G1 | Bench A passed: J1 open, VR1 fitted, no shorts, 12 V polarity right | Bench C (12 V) |
| G2 | USB name is `radioberry-juice` (task 4); 5.0 V and 3.3 V in range (bench C) | Joining the boards |
| G3 | Varying samples received with RF-IN open (task 5) | Connecting the antenna |

## Tasks

Tasks 1-3 need no hardware. Run them while Alex does bench A.

### 1. Survey saga (read only)

Record: OS and version, `uname -m`, `dpkg --print-architecture`, free disk, USB devices (`lsusb`),
any other `0403:6010` device, whether port 1024 is in use (UDP and TCP), firewall state, network
interface names, whether `sudo -n true` works, and what SDR or WWV services are running.

**Done when** the facts are in the results table of `FIRST_POWER.md`.

### 2. Get one approval for the changes (gate G0)

Build first; building changes nothing outside its folder. Clone
`https://github.com/pa3gsb/Radioberry-2.x` **outside this repo**, check out `39f6351`, and in
`juice/firmware-extended` run `make -f linux-Makefile -j2`. If a compiler is missing, that install
goes on the list below. Then run `bash install-linux.sh --dry-run`.

Ask Alex once, with the full list:

- packages to install, if any;
- the installer: `/opt/radioberry-juice`, `/usr/local/bin/radioberry-juice`,
  `/home/pi/.radioberry/`, a udev rule and helper that free FTDI `0403:6010` devices from the serial
  driver, and the `radioberry` group;
- registration: each start posts saga's MAC address, call and locator, unencrypted, to a public list
  at `www.pa3gsb.nl`. Recommended: block it with `127.0.0.1 www.pa3gsb.nl` in `/etc/hosts`. **Blocked
  unless Alex says to register;**
- firewall: the host program listens on port 1024, UDP and TCP, on every interface, with no
  password. Recommended: block port 1024 from everything but loopback, since the client runs on saga.

**Done when** Alex has answered. Install only what he approved. If he refuses the port block, tell him
that anyone on the network could key the transmitter, and wait for his decision.

### 3. Install, and write the receive-only client

Install. Set `fpga=` from the chip marking Alex reads out. Until he has read it, leave it blank; the
program then refuses to start. The `radioberry` group needs a new login: use `sg radioberry -c '...'`
rather than asking Alex to log out.

Write `tools/rb_rx.py` (Python 3; numpy is fine). It speaks openHPSDR protocol 1 to
`127.0.0.1:1024` and cannot transmit:

- options: frequency, sample rate, seconds, output file; it writes raw I/Q plus a JSON sidecar
  (UTC start, frequency, rate, packets, sequence gaps, clipped samples);
- the MOX bit is a constant 0 with no option to change it, and transmit I/Q is always zero;
- it checks every outgoing packet just before sending and exits if either MOX bit is set;
- it sends stop on every exit path, including Ctrl-C and errors.

Packet facts. "Source" was read in the Juice host program at `39f6351`. The rest was checked on
2026-12-23 against Metis "How it works" V1.33, the openHPSDR USB protocol V1.60 and the Hermes-Lite 2
wiki "Protocol" page ("Documents").

| Item | Value | Basis |
|---|---|---|
| Discovery | send `EF FE 02`; reply is 60 bytes, `EF FE 02`, then address, version, board id `06` | Source |
| Start / stop | `EF FE 04 01` / `EF FE 04 00` | Source |
| Data to radio | 1032 bytes, header `EF FE 01 02` | Source |
| MOX | bit 0 of byte 11 (first frame) and of byte 523 (second frame) | Source |
| Size to send | always send full 1032-byte packets for start and stop too: the program forwards 1032 bytes from its buffer to the radio | Source |
| Data from radio | 1032 bytes; sequence number in bytes 4-7, big-endian | Documents |
| Frames | two of 512 bytes at offsets 8 and 520: sync `7F 7F 7F`, five control bytes C0-C4, 504 data bytes | Documents |
| Samples, one receiver | 63 per frame: I 24-bit, Q 24-bit, mic 16-bit, big-endian | Documents |
| Rate | C0 = `00`, C1 bits 0-1: 48, 96, 192, 384 kHz | Documents |
| Receive frequency | C0 = `04`, C1-C4 = Hz, big-endian | Documents |
| Receive gain | Hermes-Lite 2 register `0x0A` | Documents |
| Keep-alive | keep sending data packets while receiving, or the radio may stop | Documents |

Test it against a small fake radio on loopback before any hardware: a known tone comes out at the
right frequency, dropped packets are counted, and no packet the client ever sends has MOX set.

**Done when** the program is installed, the client's tests pass and both are pushed.

### 4. Juice on USB alone (bench B)

Ask Alex to plug in USB: no 12 V, Radioberry not attached. LED D5 should light. Check:

- `lsusb` shows `0403:6010`;
- `iProduct` is `radioberry-juice`. If not, stop: the EEPROM needs programming with FT_Prog on
  Windows. That is a separate job; tell Alex what is needed;
- `ftdi_sio` has let go of both interfaces.

Do not start the host program here. With no radio attached it waits forever for the FPGA.

Ask Alex to unplug USB, then, with G1 passed, to do bench C and read out both voltages.

**Done when** gate G2 has passed.

### 5. Load the FPGA and get samples (bench D)

After Alex joins the boards, applies 12 V and plugs in USB, ask for the supply current and whether
anything is hot. Then start `radioberry-juice` with its output going to a log file.

- Its "gateware activated" message is **not** proof: it does not confirm the FPGA's
  configuration-done signal.
- Proof is `rb_rx.py` receiving samples that vary, with RF-IN open, for 60 s with no sequence gaps.

If it fails, use the symptom table in `FIRST_POWER.md`. If USB transfers fail with `errno=12`, note
that saga has had memory fragmentation under the SDRplay driver (phoenix-wwv `NOTES.md`, Live host).

**Done when** gate G3 has passed. Record the noise floor in dBFS, the rate and the current.

### 6. Receive WWV (bench E)

Ask Alex to connect the receive antenna to **RF-IN** (X401) and keep other transmitters off. Then:

1. Record 60 s each at 2.5, 5, 10, 15 and 20 MHz, at 48 kHz. Note noise floor and clipping.
2. Pick the strongest. Confirm it is WWV, not just a carrier: 5 ms ticks of 1000 Hz once a second
   (1200 Hz is WWVH) and the 100 Hz time-code subcarrier, after AM detection.
3. Frequency error: ppm = carrier offset in Hz / frequency in MHz. Repeat on a second band if one is
   audible; the two should agree within the shift that propagation causes.
4. Record 10 minutes on the best band. Count sequence gaps and `us stream` messages in the log.

If no band shows WWV but the noise floor rose with the antenna, try again at another time of day
before suspecting the hardware.

**Done when** WWV is confirmed, ppm is recorded and the 10-minute run has zero gaps.

### 7. Shut down and report

Stop the client, then Ctrl-C the host program, then ask Alex to pull USB, then 12 V. Fill in the
results table in `FIRST_POWER.md`, correct any step that was wrong, and push. Keep I/Q recordings out
of git; record their path. Leave no service running and nothing set to start at boot.

Tell Alex: does it work, the ppm figure, anything odd, and what you left installed on saga.

## Not in this plan

- Transmit, amplifier, filters, tuner, T/R switch.
- Decoding WWV time. `wwv_live` in phoenix-wwv accepts only sample rates that are multiples of
  50 kHz, so the Radioberry's rates need a converter there first.
- Feeding the 110A modem or ALE.
