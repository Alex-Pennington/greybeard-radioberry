#!/usr/bin/env python3
"""Decode one long recording with the modem's own live receiver and compare it with the data file bit by bit. CI only.

    python3 -I hours_decode.py BUNDLE MODE.json AUDIO.wav WORK

AUDIO is 48 kHz mono, fed as fast as the receiver takes it. The data file lies beside MODE.json. Prints one line of figures;
exit 0 if the right mode came through with every bit right, none missing or extra, and the end of message. docs/HOURS_99.md.
"""
import json
import resource
import sys
import time
from pathlib import Path

sys.dont_write_bytecode = True


def main():
    bundle, line, audio, work = (Path(x).resolve() for x in sys.argv[1:])
    sys.path[:0] = [str(bundle), str(bundle / "conformance"), str(bundle / "pylib")]
    import runner_lib as R
    import stream_rx
    row = json.loads(line.read_text())
    work.mkdir(parents=True)
    began = time.monotonic()
    found = dict(mode=row["mode"], data_s=row["data_s"], bits=8 * row["bytes"])
    try:
        got, status, _ = stream_rx.receive_stream(dict(family=row["receiver"]), R.Tools(bundle / "build"), audio, work, {})
        errors = R.count_errors_stream([(line.parent / row["payload"]).read_bytes()], got)
        mode = status["mode_decoded"] or "none"
        if row["receiver"] == "appd" and mode.startswith("WID"):
            wid, _, interleaver = mode[3:].partition(" ")
            mode = f"D{wid}{interleaver[:1].upper()}"
        found.update(found=mode, bursts=status["messages"], eom=status["eom"], bits_received=errors["delivered_bits"],
                     wrong=errors["bit_errors"] - errors["missing_bits"] - errors["extra_bits"], missing=errors["missing_bits"],
                     extra=errors["extra_bits"], slip=errors["slip_hint"])
        good = mode == row["tool_mode"] and status["messages"] == 1 and status["eom"] and not errors["bit_errors"]
    except R.RunError as e:
        found["failed"], good = str(e), False
    used = resource.getrusage(resource.RUSAGE_CHILDREN)
    found.update(receiver_mib=used.ru_maxrss // 1024, receiver_cpu_s=round(used.ru_utime + used.ru_stime), wall_s=round(time.monotonic() - began))
    print("EXACT" if good else "NOT EXACT", json.dumps(found), flush=True)
    return int(not good)


if __name__ == "__main__":
    sys.exit(main())
