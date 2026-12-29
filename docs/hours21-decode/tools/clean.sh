#!/bin/bash
# Clean reruns, one at a time, each in its own systemd user scope (not inside claude-daemon.service's 9 GiB cgroup).
# Try 3; if it fails, try 4 (task step 6).
H=/scratch/hours21
for M in 75S 75L 150S 600S 1200S C3200M C3200L; do
  systemd-run --user --scope --quiet --unit=hours21-$M-t3 -p MemoryMax=20G $H/tools/decode.sh $M 3
  grep -q '"rc":0' $H/work/$M/meta3.json || systemd-run --user --scope --quiet --unit=hours21-$M-t4 -p MemoryMax=20G $H/tools/decode.sh $M 4
done
echo CLEAN DONE
