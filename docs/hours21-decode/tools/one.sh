#!/bin/bash
# one.sh MODE: prep (verify + join) then decode; a fail is decoded once more (task step 6).
M=$1; H=/scratch/hours21
D=$(ls -d $H/incoming/hours-*-$M | head -1)
[ -d $H/work/$M ] || python3 -I $H/tools/prep_hour.py "$D" $H/work/$M > $H/work/prep-$M.txt 2>&1 || { echo "$M PREP FAILED"; exit 1; }
[ -e $H/work/$M/meta1.json ] || TMPDIR=$H/tmp $H/tools/decode.sh $M 1
if ! grep -q '"rc":0' $H/work/$M/meta1.json && [ ! -e $H/work/$M/meta2.json ]; then TMPDIR=$H/tmp $H/tools/decode.sh $M 2; fi
