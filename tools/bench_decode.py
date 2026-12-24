#!/usr/bin/env python3
"""Decode a folder of segments with the recording-decode bundle and count the modes that came through exactly.

    python3 -I bench_decode.py BUNDLE SET SEGMENTS OUT [--jobs 4] [--need 99]   segments of cut.py: one line per segment
    python3 -I bench_decode.py BUNDLE SET SEGMENTS OUT --sweep                  segments of bench_sim.py sweep

SET is the signal set. Its manifest says by the seed of the data which mode a segment must have.
Exact: every burst whole, no wrong or extra bit, end of message found. A sweep goes down from the highest ratio to the first
failure. Exit 1 when fewer than --need modes are exact. Standard library only. docs/BENCH_99.md.
"""
import argparse
import json
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.dont_write_bytecode = True


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("bundle", type=Path)
    p.add_argument("set", type=Path)
    p.add_argument("segments", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--sweep", action="store_true")
    p.add_argument("--need", type=int, default=0)
    a = p.parse_args()
    a.bundle, a.segments, a.out = a.bundle.resolve(), a.segments.resolve(), a.out.resolve()
    sys.path.insert(0, str(a.bundle))
    import record
    signals = {r["seed"]: r for r in json.loads((a.set / "manifest.json").read_text())["signals"]}
    a.out.mkdir(parents=True)

    def decode(name):
        """(mode, exact, text)"""
        known = json.loads((a.segments / (name + ".json")).read_text())["known"]
        sent = [signals[k["seed"]] for k in known]           # more than one only if cut.py could not part them
        mode = ",".join(s["mode"] for s in sent)
        r = subprocess.run([sys.executable, "-I", "decode_task.py", "--segment", str(a.segments / (name + ".wav")), "--task-id", name,
                            "--out", str(a.out / (name + ".txt")), "--work-dir", str(a.out / "work" / name)],
                           cwd=a.bundle, capture_output=True, text=True, timeout=1800)
        if r.returncode:
            return mode, False, f"no record: exit {r.returncode}: {r.stderr.strip()[-300:]}"
        facts = record.read((a.out / (name + ".txt")).read_text())
        c = record.counts(facts)
        found = ",".join(b["mode"] for b in facts["bursts"]) or "none"
        right = found == ",".join(s["tool_mode"] for s in sent)
        return mode, right and record.exact(facts), (f"found {found}, sent {c['sent']} bits, wrong {c['wrong']}, missing {c['missing']}, "
                                                     f"extra {c['extra']}, end of message {c['eom']}")

    names = sorted(f.stem for f in a.segments.glob("*.wav"))
    good = set()
    with ThreadPoolExecutor(a.jobs) as pool:
        if a.sweep:
            steps = {}
            for name in names:
                mode, snr = re.fullmatch(r"(\w+)_([+-]\d+)", name).groups()
                steps.setdefault(mode, []).append((int(snr), name))

            def down(mode):
                lowest = None
                for snr, name in sorted(steps[mode], reverse=True):
                    _, exact, text = decode(name)
                    if not exact:
                        return mode, lowest, f"at {snr} dB {text}"
                    lowest = snr
                return mode, lowest, "never failed"
            for mode, lowest, text in pool.map(down, steps):
                print(f"SWEEP\t{mode}\t{lowest}\t{text}", flush=True)
                good |= {mode} if lowest is not None else set()
        else:
            for mode, exact, text in pool.map(decode, names):
                print(f"{'EXACT' if exact else 'NOT EXACT'}\t{mode}\t{text}", flush=True)
                good |= set(mode.split(",")) if exact else set()
    print(f"TOTAL {len(good)} modes exact of {len(steps) if a.sweep else len(names)} {'modes' if a.sweep else 'segments'}")
    return int(len(good) < a.need)


if __name__ == "__main__":
    sys.exit(main())
