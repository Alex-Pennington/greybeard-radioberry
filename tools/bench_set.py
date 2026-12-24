#!/usr/bin/env python3
"""Make the signal set of the 99-mode bench test, or the hours of the hour test: 48 kHz 16-bit mono WAV files. CI only.

    python3 -I bench_set.py BUNDLE OUT [--seed 99] [--modes A,B]     a short burst per mode, and manifest.json
    python3 -I bench_set.py BUNDLE OUT --data-s 3600 --modes A,B     one unbroken transmission per mode: MODE.wav, MODE.bin
                                                                     (its data) and MODE.json (its manifest line)

BUNDLE is the unpacked recording-decode bundle of greybeard-pi-cluster. The modes and the way to start each transmitter come from
it. A short burst has the bundle's own length and known data: record.known_bytes(seed, bytes). docs/BENCH_99.md.
With --data-s the data lasts at least that long, preamble and end not counted, and is the 2047 test pattern. docs/HOURS_99.md.
"""
import argparse
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

FS = 9600                          # as the bundle's demo_task.py makes them
PACKET = 126                       # samples; rb_play.PACKET
EOM = 0x4B65A5B2                   # MIL-STD-188-110 end of message, leftmost bit first
PATTERN = ("2047-bit test pattern of ITU-T O.153, x^11 + x^9 + 1: a shift register of 11 stages, all ones at the start; the output is "
           "stage 11; stages 9 and 11 added modulo 2 go into stage 1")


def pattern(np):
    """One period, in the order of time."""
    state, period = 0x7FF, []
    for _ in range(2047):
        period.append(state >> 10)
        state = (state << 1 | (state >> 10 ^ state >> 8) & 1) & 0x7FF
    return np.array(period, np.uint8)


def pattern_bytes(np, count, order):
    """`count` bytes that a transmitter with this order of the bits in a byte sends as the unbroken pattern."""
    bits = np.resize(pattern(np), 8 * 2047)                            # repeats after 2047 bytes
    whole = np.packbits(bits, bitorder=order).tobytes()
    return (whole * (count // len(whole) + 1))[:count]


def holds_eom(np, data, order):
    """Is the end of message in the data, at any bit?"""
    data = data[:2 * 2047 + 4]                                         # all there is: it repeats after 2047 bytes
    bits = "".join(map(str, np.unpackbits(np.frombuffer(data, np.uint8), bitorder=order)))
    return f"{EOM:032b}" in bits


def sha256(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("bundle", type=Path)
    p.add_argument("out", type=Path)
    p.add_argument("--seed", type=int, default=99)
    p.add_argument("--modes")
    p.add_argument("--data-s", type=int, help="seconds of data in each file")
    a = p.parse_args()
    root = a.bundle.resolve()
    sys.path[:0] = [str(root), str(root / "conformance"), str(root / "pylib")]
    import modes
    import record
    import runner_lib as R
    np, tools = R.np, R.Tools(root / "build")
    a.out.mkdir(parents=True)
    commit, rows = (root / "modem_commit.txt").read_text().strip(), []
    for mode in a.modes.split(",") if a.modes else modes.MODES:
        kind, (n, il) = modes.receiver(mode), modes.split(mode)
        seed, count = 1000 * a.seed + modes.MODES.index(mode), modes.bps(mode) * modes.data_s(mode) // 8
        name = f"{len(rows) + 1:02d}-{mode}.wav"
        if a.data_s:
            name, count, order = f"{mode}.wav", modes.bps(mode) * a.data_s // 8, "big" if kind == "appd" else "little"
        with tempfile.TemporaryDirectory(dir=a.out) as d:
            data, wav, low, high = (Path(d) / x for x in ("in.bin", "tx.wav", "low.wav", "high.wav"))
            data.write_bytes(pattern_bytes(np, count, order) if a.data_s else record.known_bytes(seed, count))
            cmd = {"serial": ["modem_tx_wav", "--mode", mode, data, wav],
                   "appc": ["appc_tx", "--mode", modes.tool_name(mode), "--out-rate", FS, "--in", data, "--out", wav],
                   "appd": ["m110d_tx", "--wid", n, "--interleaver", dict(U="us", S="s", M="m", L="l").get(il), "--rate", FS,
                            "--in", data, "-o", wav]}[kind]
            r = R._run([tools.require(cmd[0]), *cmd[1:]])
            if r.returncode:
                sys.exit(f"{mode}: {cmd[0]} exit {r.returncode}: {r.stderr[-300:]}")
            R.convert_wav(wav, low, FS, remove_src=True)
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
            for at in range(0, w.n, 1 << 20):
                out.write(w.read(at, at + (1 << 20)))
            out.write(np.zeros(-samples % PACKET, "<i2"))
            out.close()
            samples += -samples % PACKET
            shutil.move(high, a.out / name)
            if a.data_s:
                shutil.move(data, a.out / f"{mode}.bin")
        row = dict(file=name, mode=mode, receiver=kind, tool_mode=modes.tool_name(mode), seed=seed, bytes=count, samples=samples,
                   length_s=round(samples / 48000, 3), sha256=sha256(a.out / name),
                   table_snr_db=modes.requirement(mode, R.TABLES)[1])
        if a.data_s:
            payload = (a.out / f"{mode}.bin").read_bytes()
            if holds_eom(np, payload, order):
                sys.exit(f"{mode}: the end of message is in the data")
            del row["seed"]
            row.update(schema="hour/1", number=modes.MODES.index(mode) + 1, bps=modes.bps(mode), data_s=8 * count / modes.bps(mode),
                       payload=f"{mode}.bin", payload_sha256=hashlib.sha256(payload).hexdigest(), pattern=PATTERN,
                       bit_order="in each byte of the payload file the " + ("highest" if order == "big" else "lowest") + " bit is sent first",
                       modem_commit=commit)
            (a.out / f"{mode}.json").write_text(json.dumps(row, indent=1) + "\n")
        rows.append(row)
    if not a.data_s:
        (a.out / "manifest.json").write_text(json.dumps(dict(
            schema="bench-set/1", modem_commit=commit, data="conformance", set_seed=a.seed, signals=rows), indent=1) + "\n")
    print(f"{len(rows)} modes, {sum(r['length_s'] for r in rows):.0f} s, longest {max(r['length_s'] for r in rows):.1f} s")


if __name__ == "__main__":
    main()
