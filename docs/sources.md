# Sources

Everything the documents in this folder rely on. Repositories are pinned to the commit I read. Web pages and PDFs were read on 2026-12-15; where the fetch returned a stored copy, its date is given.

Nothing from these sources is copied into this repository. None of the repositories has a LICENSE file and none of the vendor documents states a license, so everything is linked only.

## Repositories

| Source | Commit read | Commit date | License |
|---|---|---|---|
| [pa3gsb/Radioberry-2.x](https://github.com/pa3gsb/Radioberry-2.x) | `39f6351f167e7dc3925debac8bf07ec9392cf4df` | 2026-12-02 | No LICENSE file; `radioberry.c` alone has an Unlicense header |
| [pa3gsb/Radioberry-2.x wiki](https://github.com/pa3gsb/Radioberry-2.x/wiki) | `141687a155526dcc432c6f6061c049c50553f841` | 2026-12-02 | none stated |
| [pa3gsb/RB2AMPController](https://github.com/pa3gsb/RB2AMPController) | `d4eafb9ef395d814eba50a008d92baee8b0b216c` | 2024-08-25 | No LICENSE file |
| [Dfinitski/N7DDC-ATU-100-mini-and-extended-boards](https://github.com/Dfinitski/N7DDC-ATU-100-mini-and-extended-boards) | `430d02127d270eb1737f2c236349884c6dc51c62` | 2024-02-18 | No LICENSE file |

### Files read in those repositories

| File | Used for |
|---|---|
| Radioberry-2.x `hardware/radio/Radioberry.xml` | Radio power, RX/TX ports, CN301 |
| Radioberry-2.x `hardware/juice/radioberry-juice.xml`, `hardware/juice/release/beta2/scheme/radioberry-juice.pdf` | Juice power, USB, J5, DB1 |
| Radioberry-2.x `juice/firmware-extended/pa.c`, `radioberry.c`, `radioberry.props`, `README.md` | Amplifier protocol, LPF codes, power calculation, start order, build |
| Radioberry-2.x wiki `Home.md`, `Radioberry-In-Output.md`, `Radioberry-preamp.md` | Frequency range, FPGA, IO header |
| RB2AMPController `firmware/rb2ampcontroller/main.c` | Protocol, sequencing, fan, temperature, pins |
| RB2AMPController `hardware/RB2AMPController.xml`, `RB2AMPController.kicad_pcb` | Connectors, LPF driver, dividers |
| RB2AMPController `hardware/release/beta0.1/README.txt`, `pcb/RB2AMPController-F_Cu.gtl`, `pcb/RB2AMPController-B_Cu.gbl` | LPF driver footprint fault |
| ATU-100 `ATU_100_EXT_board/Schematic_ATU-100 7x7.pdf` | Relays, drivers, pin map, tandem match |
| ATU-100 `ATU_100_EXT_board/ATU_100_EXT_board_User_Manual/ENG_ATU-100_Extended_Board_User_Manual.pdf` | Supply, power, range, settings |
| ATU-100 `ATU_100_EXT_board/FirmWare_PIC16F1938/1938_EXT_board_sources_V_3.2/` (`main.c`, `pic_init.h`) | Pin names, relay delay, L_invert |
| ATU-100 `README.md` | Detector voltage limit |

## Vendor pages and documents

| Source | Read | Notes |
|---|---|---|
| [QRP Labs ULPF shop page](https://shop.qrp-labs.com/ULPF) | 2026-12-15 | $16 |
| [QRP Labs Ultimate LPF page](http://qrp-labs.com/ultimatelpf) | 2026-12-15 | |
| [ULPF assembly manual Rev 5](https://qrp-labs.com/images/ultimatelpf/assembly_ulpf2.pdf) | 2026-12-15 | v8, 06-Jan-2022 |
| [ULPF relay driver page](https://qrp-labs.com/ultimatelpf/relaydriver.html) | 2026-12-15 | |
| [QRP Labs LPF kit shop page](https://shop.qrp-labs.com/LPF) | 2026-12-15 | $4.60 |
| [QRP Labs LPF kit page](http://qrp-labs.com/lpfkit) | 2026-12-15 | |
| [LPF kit assembly manual](https://qrp-labs.com/images/lpfkit/assembly_LT.pdf) | 2026-12-15 | |
| [QRP Labs 10 W linear shop page](https://shop.qrp-labs.com/linear) | 2026-12-15 | $26 |
| [QRP Labs linear page](http://qrp-labs.com/linear) | 2026-12-15 | stored copy of 2026-10-25 |
| [Linear assembly manual rev 2.00](https://qrp-labs.com/images/linear/PA_Assembly_200.pdf) | 2026-12-15 | stored copy of 2026-11-25; 13-Dec-2023 |
| [QRP Labs dummy load shop page](https://shop.qrp-labs.com/dummy) | 2026-12-15 | $8.50 |
| [Dummy load manual](https://www.qrp-labs.com/images/dummyload/dummyload.pdf) | 2026-12-15 | |
| [Easy TR Switch page](https://qrpkits.com/eztrswitch.html) | 2026-12-15 | $20 |
| [Easy TR Switch manual](https://qrpkits.com/files/EasyTRSW3_20171212.pdf) | 2026-12-15 | dated 2017-12-12 in the file name |
| [Kits and Parts SWR bridge V1.5 page](https://kitsandparts.com/bridge1.5.php) | 2026-12-15 | price not shown |
| [Kits and Parts SWR bridge V1.4 manual](https://kitsandparts.com/Manual_SWR_Bridge_14.pdf) | 2026-12-15 | |
| [Kits and Parts SWR bridge V1.4 schematic](https://kitsandparts.com/minikits/bridge1.4_sch.png) | 2026-12-15 | |

## Datasheets

| Source | Read | Notes |
|---|---|---|
| [TI ULN2803A datasheet](https://www.ti.com/document-viewer/uln2803a/datasheet) | 2026-12-15 | SLRS049H, Feb 2017 |
| [onsemi 2N7002E datasheet](https://www.onsemi.com/pdf/datasheet/2n7002e-d.pdf) | 2026-12-15 | Rev 8, Oct 2023; the "E" variant, used as the closest match to the 2N7002 on the ATU board |
| [HUIKE HK4100F datasheet](https://atta.szlcsc.com/upload/public/pdf/source/20151106/1457707547808.pdf) | 2026-12-15 | undated |
| Analog Devices AD9866 datasheet, in the Radioberry repo at `docs/AD9866.pdf` | 2026-12-15 | |
