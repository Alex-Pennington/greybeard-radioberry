#!/bin/bash
# Temporary: which build gives which bits, and how fast. Two builds that agree everywhere have the same checksum.
set -e
d=$(mktemp -d)
gcc --version | head -1; uname -m; grep -m1 -E "model name|CPU part" /proc/cpuinfo
python3 -c "
import sys; sys.path.insert(0,'tools')
import numpy as np, test_sdrplay as t
for r,(fs,_) in t.PLANS.items(): np.tile(t.noise(fs),(2,1)).tofile(f'$d/in{r}')"
i=0
sed "s/ -ffp-contract=off$//" tools/sdrplay/Makefile >"$d/Makefile"      # without the flag, unless it is asked for
for flags in "-O3" "-O1 -g -fsanitize=address,undefined" "-O3 -ffp-contract=off" "-O1 -g -fsanitize=address,undefined -ffp-contract=off"; do
  i=$((i + 1)); make -s -C tools/sdrplay -f "$d/Makefile" bench OUT="$d/$i" CFLAGS="$flags"
  echo "== $flags: fused instructions in the program: $(objdump -d "$d/$i/iq_bench" | grep -cE 'fmla|fmadd|fmls|fmsub|fnmadd|fnmsub' || true)"
  for r in 48000 96000 192000; do echo "$r $("$d/$i/iq_bench" filter $r "" cs24_32 <"$d/in$r" | sha256sum | cut -c1-16)"; "$d/$i/iq_bench" filter $r "" cs24_32 <"$d/in$r" >"$d/$i.$r"; done
done
python3 - <<P
import numpy as np
for a,b in ((1,2),(3,4),(1,3)):
    for r in (48000,96000,192000):
        x,y=(np.fromfile(f"$d/{n}.{r}","<i4").astype(int) for n in (a,b))
        print("builds",a,b,r,"values that differ: %.3f %%"%(100*(x!=y).mean()),"by at most",abs(x-y).max())
P
for round in 1 2 3 4 5; do for n in 1 3; do for r in 48000 96000 192000; do
  echo "$n $("$d/$n/iq_bench" bench $r "" 60)" >>"$d/speed"; done; done; done
python3 - <<P
import json
best={}
for l in open("$d/speed"):
    n,j=l.split(" ",1); j=json.loads(j); k=n,j["output_rate"]; best[k]=min(best.get(k,9),j["cpu_s_per_signal_s"])
for (n,r),v in sorted(best.items()): print("-O3" if n=="1" else "-O3 -ffp-contract=off",r,v,"processor s per s, best of 5")
P
