#!/bin/bash
# Build and run every test. Needs: apt install g++ gcc-avr avr-libc arduino-core-avr libsimavr-dev libelf-dev
# Run it on an otherwise idle machine: the simulated Nano runs in real time, and load shows up as delay.
set -euo pipefail
cd "$(dirname "$0")/.."; mkdir -p build; B=$PWD/build
A=/usr/share/arduino/hardware/arduino/avr
F="-mmcu=atmega328p -DF_CPU=16000000L -DARDUINO=10819 -DARDUINO_AVR_NANO -DARDUINO_ARCH_AVR -Os -ffunction-sections -fdata-sections -I$A/cores/arduino -I$A/variants/eightanaloginputs -Iamp_controller"
X="-std=gnu++11 -fno-exceptions -fno-threadsafe-statics"
for f in "$A"/cores/arduino/*.c;   do avr-gcc $F -w -c "$f" -o "$B/core_$(basename "$f").o"; done
for f in "$A"/cores/arduino/*.cpp; do avr-g++ $F $X -w -c "$f" -o "$B/core_$(basename "$f").o"; done
{ echo '#include <Arduino.h>'; cat amp_controller/amp_controller.ino; } > "$B/fw.cpp"
# The same sketch, but it hangs on purpose at 7,199,999 Hz, to test the stalled-program cutoff.
sed 's/^  Inputs in;$/  if (host_freq == 7199999UL) for (;;) {}\n&/' "$B/fw.cpp" > "$B/hang.cpp"
if cmp -s "$B/fw.cpp" "$B/hang.cpp"; then echo "could not insert the hang"; exit 1; fi
for n in fw hang; do avr-g++ $F $X -Wall -Wextra -c "$B/$n.cpp" -o "$B/$n.o"; avr-gcc -mmcu=atmega328p -Os -Wl,--gc-sections -o "$B/$n.elf" "$B/$n.o" "$B"/core_*.o -lm; done
g++ -std=c++17 -O2 -Wall -Wextra -Iamp_controller test/logic_test.cpp -o "$B/logic_test"
gcc -O2 test/sim.c -o "$B/sim" -lsimavr -lutil -lelf
gcc -O2 -Wall -Wextra test/link.c -o "$B/link" -lpthread
"$B/logic_test"; python3 test/hang.py "$B/hang.elf"; python3 test/end_to_end.py "$B/fw.elf"
