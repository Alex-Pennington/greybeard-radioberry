#!/bin/bash
H=/scratch/hours21
until grep -q "COPIED ALL" $H/copy.log && [ -e $H/work/4800S/meta1.json ] && [ -e $H/work/C4800VS/meta1.json ]; do sleep 60; done
printf '%s\n' 75S 75L 150S 150L 300S 300L 600S 600L 1200S 1200L 2400S 2400L C3200US C3200VS C3200S C3200M C3200L C3200VL C4800US \
  | xargs -P 3 -I{} $H/tools/one.sh {}
echo QUEUE DONE
