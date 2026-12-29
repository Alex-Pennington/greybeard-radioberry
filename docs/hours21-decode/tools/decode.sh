#!/bin/bash
# usage: decode.sh MODE TRY   -- runs hours_decode.py from the greybeard-radioberry clone at 76dccac (tool unchanged since 4902a4d)
set -u
M=$1; T=$2; H=/scratch/hours21
cd $H/work/$M || exit 9
rm -rf $H/work/$M/rx$T
START=$(date -u +%FT%TZ)
python3 -I /home/rayven/greybeard-radioberry/tools/hours_decode.py $H/bundle $H/work/$M/$M.json $H/work/$M/audio.wav $H/work/$M/rx$T > $H/work/$M/result$T.txt 2> $H/work/$M/stderr$T.txt
RC=$?
echo "{\"mode\":\"$M\",\"try\":$T,\"start\":\"$START\",\"end\":\"$(date -u +%FT%TZ)\",\"rc\":$RC,\"host\":\"$(hostname)\"}" > $H/work/$M/meta$T.json
echo "$M try$T rc=$RC $(cat $H/work/$M/result$T.txt)"
