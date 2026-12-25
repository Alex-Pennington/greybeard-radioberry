#!/usr/bin/env python3
"""The recorder computer's side of hours_run.py. The runner on the Pi starts this program over ssh; do not start it by hand.
docs/HOURS_99.md. Receive only. It needs only Python; rx_record.py beside it needs NumPy.

    rec_host.py check DIR                              free space, other users of the receiver, missing files
    rec_host.py clock                                  the time, once for each line that comes in
    rec_host.py record DIR NAME SECONDS OPTION...      run rx_record.py OPTION... into DIR/NAME
    rec_host.py list DIR NAME                          the files of DIR/NAME, and whether it is still recorded
    rec_host.py get DIR NAME FILE                      one file, to stdout
    rec_host.py delete DIR NAME FILE...                these files, and the folder if that empties it

"record" ends the recorder with SIGTERM, so that it closes its files, when a line "stop" comes in, when stdin ends, when
nothing has come in for SECONDS, or at a signal. It never signals a process that it did not start.
Exit codes of "record": that of rx_record.py, or 7 if it was not started.
"""
import ctypes
import fcntl
import json
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME, FILE = r"hours-\d{8}T\d{6}_\d{6}-\w+", r"rx-[\w.-]+|recorder\.log"
LOCK = ".rec_host.lock"
NOT_STARTED = 7
STOP_S = 60                 # for the recorder to close its files
WRITTEN = 48000             # bytes of I/Q that show that samples are being written


def arguments(pid):
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")
    except OSError:
        return [""]


def users():
    """Programs that record or hold the receiver, as far as they can be seen. The API itself gives a receiver to one only."""
    found = []
    for pid in (int(p) for p in os.listdir("/proc") if p.isdigit()):
        if pid == os.getpid():
            continue
        names = [os.path.basename(x) for x in arguments(pid)[:4]]
        hit = names[0].startswith("sdrplay_iq") or names[0] == "rx_record.py" or \
            names[0].startswith("python") and "rx_record.py" in names[1:]
        if not hit and not names[0].startswith("sdrplay_api"):      # the maker's service
            try:
                hit = "libsdrplay_api" in Path(f"/proc/{pid}/maps").read_text()    # of this user's own processes only
            except OSError:
                pass
        if hit:
            found.append(f"{names[0]} (process {pid})")
    return found


def check(folder):
    near = folder.resolve()
    while not near.exists():
        near = near.parent
    needed = ("rx_record.py", "rb_rx.py", "sdrplay/build/sdrplay_iq")
    return {"free": shutil.disk_usage(near).free, "busy": users(), "missing": [n for n in needed if not (HERE / n).is_file()]}


def recording(folder, name):
    """Is DIR/NAME still being written?"""
    try:
        with open(folder / LOCK) as f:
            fcntl.flock(f, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        if (folder / LOCK).read_text() == name:
            return True
    except FileNotFoundError:
        pass
    here = str((folder / name).resolve())
    return any(here in arguments(p) for p in os.listdir("/proc") if p.isdigit() and int(p) != os.getpid())


def record(folder, name, silence, options):
    out = bytearray()

    def refuse(why):
        print(f"rec_host: REFUSED: {why}", flush=True)
        return NOT_STARTED

    folder.mkdir(parents=True, exist_ok=True)
    lock = open(folder / LOCK, "a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return refuse("another recording is made in this folder")
    lock.truncate(0)
    lock.write(name)
    lock.flush()
    if busy := users():
        return refuse(f"the receiver is in use: {', '.join(busy)}")
    hour = (folder / name).resolve()
    try:
        hour.mkdir()
    except FileExistsError:
        return refuse(f"{name} exists")

    why = []
    for s in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(s, lambda n, _: why.append(signal.Signals(n).name))
    prctl = ctypes.CDLL(None).prctl
    with open(hour / "recorder.log", "w") as log:
        # If this program is killed, the kernel sends the recorder SIGTERM (1 is PR_SET_PDEATHSIG).
        p = subprocess.Popen([sys.executable, str(HERE / "rx_record.py"), *options, "--out-dir", str(hour), "--name", "rx"],
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True,
                             preexec_fn=lambda: prctl(1, signal.SIGTERM))
    tail = open(hour / "recorder.log", "rb")
    os.set_blocking(1, False)           # a network that stands still must not stop this loop
    heard, told, writes, open_in = time.monotonic(), None, False, [0]

    def forward():
        try:
            del out[:os.write(1, out)]
        except BlockingIOError:
            pass
        except OSError:
            why.append("the connection is closed")
            out.clear()

    while True:
        if open_in and select.select(open_in, [], [], 0.1)[0]:
            try:
                got = os.read(0, 4096)
            except BlockingIOError:
                got = None
            except OSError:
                got = b""
            if got == b"":
                why.append("the connection is closed")
                open_in = []
            elif got:
                heard = time.monotonic()
                if b"stop" in got:
                    why.append("the runner asked")
        elif not open_in:
            time.sleep(0.1)
        ended = p.poll()
        if time.monotonic() - heard > silence:
            why.append(f"nothing was heard for {silence:.0f} s")
        if why and told is None and ended is None:
            p.terminate()
            told = time.monotonic()
            out += f"rec_host: ending the recorder: {why[0]}\n".encode()
        if told is not None and ended is None and time.monotonic() - told > STOP_S:
            p.kill()
        out += tail.read()
        if not writes and sum(f.stat().st_size for f in hour.glob("rx-*-00000.c*") if f.exists()) >= WRITTEN:
            writes = True
            out += b"rec_host: WRITING\n"
        if out:
            forward()
        if ended is not None:
            break
    end = time.monotonic() + 10
    while out and time.monotonic() < end:
        select.select([], [1], [], 0.5)
        forward()
    return 128 - ended if ended < 0 else ended


def main(argv):
    command, *rest = argv
    if command == "clock":
        print("ready", flush=True)
        while sys.stdin.readline():
            print(repr(time.time()), flush=True)
        return 0
    folder = Path(rest[0]).expanduser()
    if command == "check":
        print(json.dumps(check(folder)))
        return 0
    name, *rest = rest[1:]
    if not re.fullmatch(NAME, name):
        raise SystemExit(f"rec_host: not the name of an hour: {name}")
    if command == "record":
        return record(folder, name, float(rest[0]), rest[1:])
    hour = folder / name
    if any(not re.fullmatch(FILE, f) for f in rest):
        raise SystemExit("rec_host: not a file of a recording")
    if command == "list":
        busy = recording(folder, name)
        files = {f.name: f.stat().st_size for f in hour.iterdir() if f.is_file()} if hour.is_dir() else None
        print(json.dumps({"recording": busy, "files": files}))
    elif command == "get":
        with open(hour / rest[0], "rb") as f:
            shutil.copyfileobj(f, sys.stdout.buffer, 1 << 20)
    elif command == "delete":
        if recording(folder, name):
            raise SystemExit(f"rec_host: {name} is still being recorded")
        for f in rest:
            (hour / f).unlink(missing_ok=True)
        if hour.is_dir() and not any(hour.iterdir()):
            hour.rmdir()
    else:
        raise SystemExit(f"rec_host: not a command: {command}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
