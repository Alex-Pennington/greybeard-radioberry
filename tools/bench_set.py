#!/usr/bin/env python3
"""Make the signal set of the 99-mode bench test: one 48 kHz 16-bit mono WAV per mode, and manifest.json. CI only.

    python3 -I bench_set.py BUNDLE OUT [--seed 99] [--modes A,B]

BUNDLE is the unpacked recording-decode bundle of greybeard-pi-cluster. The modes, the length of the data and the way to
start each transmitter come from it, and so does the known data: record.known_bytes(seed, bytes). docs/BENCH_99.md.
"""
import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path

FS = 9600                          # as the bundle's demo_task.py makes them
PACKET = 126                       # samples; rb_play.PACKET


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("bundle", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--seed", type=int, default=99)
    p.add_argument("--modes")
    a = p.parse_args()
    root = a.bundle.resolve()
    sys.path[:0] = [str(root), str(root / "conformance"), str(root / "pylib")]
    import modes
    import record
    import runner_lib as R
    np, tools = R.np, R.Tools(root / "build")
    a.out.mkdir(parents=True)
    rows = []
    for mode in a.modes.split(",") if a.modes else modes.MODES:
        kind, (n, il) = modes.receiver(mode), modes.split(mode)
        seed, count = 1000 * a.seed + modes.MODES.index(mode), modes.bps(mode) * modes.data_s(mode) // 8
        with tempfile.TemporaryDirectory(dir=a.out) as d:
            data, wav, low, high = (Path(d) / x for x in ("in.bin", "tx.wav", "low.wav", "high.wav"))
            data.write_bytes(record.known_bytes(seed, count))
            cmd = {"serial": ["modem_tx_wav", "--mode", mode, data, wav],
                   "appc": ["appc_tx", "--mode", modes.tool_name(mode), "--out-rate", FS, "--in", data, "--out", wav],
                   "appd": ["m110d_tx", "--wid", n, "--interleaver", dict(U="us", S="s", M="m", L="l").get(il), "--rate", FS,
                            "--in", data, "-o", wav]}[kind]
            r = R._run([tools.require(cmd[0]), *cmd[1:]])
            if r.returncode:
                sys.exit(f"{mode}: {cmd[0]} exit {r.returncode}: {r.stderr[-300:]}")
            R.convert_wav(wav, low, FS)
            w = R.Wav(low)
            x = w.read(0, w.n)
            on = np.flatnonzero(x)
            out = R.WavWriter(low, FS)
            out.write(x[on[0]:on[-1] + 1])
            out.close()
            samples = R.convert_wav(low, wav, 48000)
            # Whole packets of the player, with silence at the end. An earlier rb_play.py put silence into the last 11 ms of
            # the signal of any other file, which cost the last block of a short interleaver (docs/BENCH_99.md).
            w, out = R.Wav(wav), R.WavWriter(high, 48000)
            out.write(w.read(0, w.n))
            out.write(np.zeros(-samples % PACKET, "<i2"))
            out.close()
            samples += -samples % PACKET
            name = f"{len(rows) + 1:02d}-{mode}.wav"
            blob = high.read_bytes()
        (a.out / name).write_bytes(blob)
        rows.append(dict(file=name, mode=mode, receiver=kind, tool_mode=modes.tool_name(mode), seed=seed, bytes=count, samples=samples,
                         length_s=round(samples / 48000, 3), sha256=hashlib.sha256(blob).hexdigest(),
                         table_snr_db=modes.requirement(mode, R.TABLES)[1]))
    (a.out / "manifest.json").write_text(json.dumps(dict(
        schema="bench-set/1", modem_commit=(root / "modem_commit.txt").read_text().strip(), data="conformance", set_seed=a.seed,
        signals=rows), indent=1) + "\n")
    print(f"{len(rows)} modes, {sum(r['length_s'] for r in rows):.0f} s, longest {max(r['length_s'] for r in rows):.1f} s")


if __name__ == "__main__":
    main()
