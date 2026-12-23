#!/bin/bash
# Build ale-scan and ale-engine on the Pi, with no radio drivers, into ~/ale/bin.
# usage, on another computer: build_ale.sh GREYBEARD_ALE_DIR MARSCOM_LINK_DIR USER@PI
# GREYBEARD_ALE_DIR: a checkout of greybeard-ale 7fe0adc. MARSCOM_LINK_DIR: a checkout of mARScom-link main, for the two
# decoder files of its PR 10, without which one Pi 4 core cannot keep up with a channel.
set -eu
ALE=$1 LINK=$2 PI=$3 M=third_party/openALE
grep -q goertzel_tones "$LINK/$M/src/Modem/ale2g_modem.cpp" || { echo "$LINK does not have PR 10"; exit 1; }
ssh "$PI" 'mkdir -p ~/ale/src ~/ale/bin'
tar czf - -C "$ALE" src $M | ssh "$PI" 'tar xzf - -C ~/ale/src'
tar czf - -C "$LINK" $M/src/Modem/ale2g_modem.cpp $M/include/Modem/ale2g_modem.h | ssh "$PI" 'tar xzf - -C ~/ale/src'
ssh "$PI" 'set -e; cd ~/ale/src; export TMPDIR=~/ale/src; M=third_party/openALE
for t in scan engine; do
    g++ -std=c++17 -O3 -DNDEBUG -pthread -Isrc -I$M/include $(find $M/src -name "*.cpp") src/ale_$t.cpp -o ale-$t.new & p="${p:-} $!"
done; for i in $p; do wait $i; done
for t in scan engine; do mv ale-$t.new ~/ale/bin/ale-$t; done; sha256sum ~/ale/bin/*'
