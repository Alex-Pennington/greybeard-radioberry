#!/usr/bin/env bash
# Same steps as greybeard-pi-cluster 19fd35c8 workloads/mars-suite/receiver-timing/build.sh + recording-decode/build.sh,
# with the modem commit given here (named by the mARScom lead) and the work folder on /scratch. Writes /scratch/hours21/bundle.zip.
set -euo pipefail
COMMIT=7277795f3b98a300d80f2be224141048cc38aed0
PC=/scratch/hours21/pi-cluster/workloads/mars-suite
work=/scratch/hours21/build; OUT=/scratch/hours21
rm -rf "$work"; mkdir -p "$work/wheel"
git clone --quiet https://github.com/Alex-Pennington/mARScom-modem "$work/modem"
git -C "$work/modem" checkout --quiet --detach "$COMMIT"
echo "modem commit: $(git -C "$work/modem" rev-parse HEAD)"
g++ --version | head -1
cd "$work/modem"
cmake -S . -B "$work/out/dsp" -DMODEM_AIR=ON -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
cmake --build "$work/out/dsp" -j"$(nproc)" --target appc_tx appc_rx > "$work/make1.log"
cmake -S third_party/m110-modem -B "$work/out/bM" -DCMAKE_BUILD_TYPE=Release -DCMAKE_EXE_LINKER_FLAGS=-static > "$work/cmake.log" || { tail -40 "$work/cmake.log"; exit 1; }
cmake --build "$work/out/bM" -j"$(nproc)" --target m110a_rx modem_tx_wav m110d_tx m110d_rx m110_lan > "$work/make2.log"
mkdir -p "$work/out/conformance"
g++ -O2 -std=c++17 -static -o "$work/out/conformance/m110d_chan" third_party/m110-modem/m110d_chan/main.cpp
python3 -m pip download numpy==2.1.3 --quiet --no-deps --only-binary=:all: --platform manylinux_2_17_x86_64 --python-version 3.12 -d "$work/wheel"
python3 -I "$PC/receiver-timing/make_bundle.py" "$work/modem" "$work/out" "$work"/wheel/numpy-*.whl "$work/base.zip" > "$work/base-pins.json"
python3 -I "$PC/recording-decode/make_bundle.py" "$work/base.zip" "$OUT/bundle.zip" | tee "$OUT/pins.json"
