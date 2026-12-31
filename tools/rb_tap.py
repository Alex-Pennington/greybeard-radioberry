#!/usr/bin/env python3
"""Keep what the radio sends the player, by listening on loopback, and make recordings of it afterwards. Receive only.

    sudo -n rb_tap.py record --out FILE [--port 1024] [--seconds N]     until SIGINT, SIGTERM or SIGHUP
    rb_tap.py convert FILE OUTDIR [--audio-gain-db X]                   no root, no radio

The tap is a program of its own, not a part of the player, so that its faults cannot reach the keyed transmitter.
It sends nothing, binds no UDP port and takes no radio lock. It needs root (or CAP_NET_RAW) for one socket, and
gives root up before it creates any file.

FILE: fixed records of 8 bytes of the kernel's time of arrival (ns since 1970, little-endian) and the 1032 bytes of
each data packet from the radio. FILE.tx: for each packet to the radio, RECORD_TX. FILE.json: what was counted.
convert writes the files that rx_record.py writes, from the last session in FILE only: the player's unkeyed warm-up
session comes before it. Lost packets are filled with zeros and listed, as in rx_record.py.

Exit codes: 0 done, 2 refused, or the disk or the socket failed.
"""
import argparse
import hashlib
import json
import os
import pwd
import queue
import signal
import socket
import struct
import sys
import threading
import time

SIZE, RATE, PACKET = 1032, 48000, 126
RECORD = 8 + SIZE                       # of FILE
RECORD_TX = struct.Struct("<QIBB2x")    # ns, sequence number (start/stop packets: their 4th byte), packet type, MOX
DATA, START_STOP = 1, 4                 # packet types, the third byte
ETH_P_IP, SOL_PACKET, PACKET_STATISTICS, PACKET_OUTGOING = 0x0800, 263, 6, 4
SO_TIMESTAMPNS, SO_RCVBUFFORCE = 35, 33
RCVBUF = 32 << 20
START_FREE, STOP_FREE = 2.5e9, 1e9
QUEUE_PACKETS = 16000                   # about 20 s of both directions, under 20 MB: a paused SD card holds up nothing


class Stop:
    why = None


def free_bytes(path):
    s = os.statvfs(os.path.dirname(os.path.abspath(path)))
    return s.f_bavail * s.f_frsize


def open_socket():
    """Every IPv4 packet that arrives on lo. A packet that is sent is not seen: only its arrival."""
    s = socket.socket(socket.AF_PACKET, socket.SOCK_DGRAM, 0)
    try:
        s.setsockopt(socket.SOL_SOCKET, SO_TIMESTAMPNS, 1)
        try:
            s.setsockopt(socket.SOL_SOCKET, SO_RCVBUFFORCE, RCVBUF)
        except PermissionError:                     # CAP_NET_RAW without CAP_NET_ADMIN: as much as the system allows
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF)
        s.bind(("lo", ETH_P_IP))
    except BaseException:
        s.close()
        raise
    return s


def drop_privileges(environ=os.environ):
    """Back to the user who called sudo, with that user's groups."""
    if os.geteuid() or not environ.get("SUDO_UID"):
        return
    uid, gid = int(environ["SUDO_UID"]), int(environ["SUDO_GID"])
    try:
        os.initgroups(pwd.getpwuid(uid).pw_name, gid)
    except KeyError:
        os.setgroups([gid])
    os.setgid(gid)
    os.setuid(uid)


def normal_priority():
    """This program must never come before the player: give up a real-time policy that was inherited."""
    if os.sched_getscheduler(0) & ~getattr(os, "SCHED_RESET_ON_FORK", 0) in (os.SCHED_FIFO, os.SCHED_RR):
        os.sched_setscheduler(0, os.SCHED_OTHER, os.sched_param(0))
    os.nice(5)


def udp(d):
    """(source port, destination port, payload) of an IPv4 packet, or None."""
    if len(d) < 28 or d[0] >> 4 != 4 or d[9] != 17:
        return None
    n = (d[0] & 15) * 4
    return int.from_bytes(d[n:n + 2], "big"), int.from_bytes(d[n + 2:n + 4], "big"), d[n + 8:n + int.from_bytes(d[n + 4:n + 6], "big")]


def stamp(ancillary):
    for level, kind, data in ancillary:
        if level == socket.SOL_SOCKET and kind == SO_TIMESTAMPNS:
            sec, ns = struct.unpack("@qq" if len(data) >= 16 else "@ii", data[:16 if len(data) >= 16 else 8])
            return sec * 10**9 + ns
    return None


class Writer(threading.Thread):
    """All that can wait for the disk."""

    def __init__(self, files, path, stop_free, items):
        super().__init__(daemon=True)
        self.files, self.path, self.stop_free = files, path, stop_free
        self.queue, self.sha = queue.Queue(items), hashlib.sha256()
        self.error = None
        self.low = False

    def run(self):
        check, pushed, written = 0.0, 0, 0
        while (item := self.queue.get()) is not None:
            which, data = item
            if self.error or self.low:
                continue
            try:
                self.files[which].write(data)
                if which == 0:
                    self.sha.update(data)
                    written += len(data)
                if written - pushed >= 4 << 20:         # start writing now, so that the last fsync is short
                    os.posix_fadvise(self.files[0].fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
                    pushed = written
                if time.monotonic() >= check:
                    check = time.monotonic() + 1
                    self.low = free_bytes(self.path) < self.stop_free
            except OSError as e:
                self.error = str(e)
        for f in self.files:
            try:
                f.flush()
                os.fsync(f.fileno())
                f.close()
            except OSError as e:
                self.error = self.error or str(e)


def record(sock, path, port=1024, seconds=None, stop=None, start_free=START_FREE, stop_free=STOP_FREE,
           queue_packets=QUEUE_PACKETS, ready=lambda: None):
    """Write what arrives on sock until stop.why is set, seconds are over or the disk is short: (report, exit code).
    sock: recvmsg(), settimeout() and getsockopt() as of an AF_PACKET datagram socket."""
    stop = stop or Stop()
    names = [path, path + ".tx", path + ".json"]
    for name in names:
        if os.path.lexists(name):
            return {"result": f"refused: {name} exists"}, 2
    if (free := free_bytes(path)) < start_free:
        return {"result": f"refused: {free / 1e9:.2f} GB free, the minimum is {start_free / 1e9:.2f} GB"}, 2
    writer = Writer([open(names[0], "xb"), open(names[1], "xb")], path, stop_free, queue_packets)
    writer.start()
    counts = dict(rx_packets=0, tx_packets=0, tx_keyed_packets=0, dropped_in_queue=0, sequence_gaps=0, missing_packets=0,
                  sequence_restarts=0, without_timestamp=0)
    expected, first, last = None, None, None
    began_wall, end = time.time(), None if seconds is None else time.monotonic() + seconds

    def take(data, ancillary, address):
        nonlocal expected, first, last
        if address[2] == PACKET_OUTGOING or not (u := udp(data)):
            return
        source, to, p = u
        rx = source == port and len(p) == SIZE and p[:4] == b"\xef\xfe\x01\x06"
        if not rx and not (to == port and len(p) >= 8 and p[:2] == b"\xef\xfe"):
            return
        ns = stamp(ancillary)
        if ns is None:
            ns = time.time_ns()
            counts["without_timestamp"] += 1
        first, last = first or ns, ns
        if rx:
            seq = int.from_bytes(p[4:8], "big")
            if expected is not None and (lost := (seq - expected) % 2**32):
                if lost < 2**31:
                    counts["sequence_gaps"] += 1
                    counts["missing_packets"] += lost
                else:
                    counts["sequence_restarts"] += 1
            expected = (seq + 1) % 2**32
            item, name = (0, ns.to_bytes(8, "little") + p), "rx_packets"
        else:
            kind, keyed = p[2], 0
            seq = int.from_bytes(p[4:8], "big") if kind == DATA else p[3]
            if kind == DATA and len(p) == SIZE:
                keyed = (p[11] | p[523]) & 1
                counts["tx_keyed_packets"] += keyed
            item, name = (1, RECORD_TX.pack(ns, seq, kind, keyed)), "tx_packets"
        counts[name] += 1
        try:
            writer.queue.put_nowait(item)
        except queue.Full:
            counts["dropped_in_queue"] += 1

    result = None
    try:
        sock.settimeout(0.2)
        ready()
        while not stop.why and not writer.error and not writer.low:
            if end is not None and time.monotonic() >= end:
                break
            try:
                data, ancillary, _, address = sock.recvmsg(2048, 128)
            except (TimeoutError, BlockingIOError):
                continue
            take(data, ancillary, address)
        sock.settimeout(0)                              # what already waits in the kernel
        drain = time.monotonic() + 1
        while time.monotonic() < drain:
            try:
                data, ancillary, _, address = sock.recvmsg(2048, 128)
            except (TimeoutError, BlockingIOError):
                break
            take(data, ancillary, address)
    except OSError as e:
        result = f"the socket failed: {e}"
    kernel = None
    try:
        kernel = struct.unpack("II", sock.getsockopt(SOL_PACKET, PACKET_STATISTICS, 8))[1]
    except (OSError, AttributeError, struct.error):
        pass
    writer.queue.put(None)
    writer.join()
    if writer.error:
        result = f"writing failed: {writer.error}"
    elif writer.low:
        result = f"stopped: less than {stop_free / 1e9:.2f} GB free"
    code = 2 if result else 0

    def utc(seconds):
        import datetime
        return datetime.datetime.fromtimestamp(seconds, datetime.timezone.utc).isoformat(timespec="microseconds")
    report = {"result": result or "ok", "ended_by": stop.why or "--seconds", "port": port, "record_bytes": RECORD, **counts,
              "kernel_drops": kernel, "start_utc": utc(began_wall), "end_utc": utc(time.time()),
              "first_packet_utc": first and utc(first / 1e9), "last_packet_utc": last and utc(last / 1e9),
              "sha256": writer.sha.hexdigest(), "peak_memory_mb": peak_memory_mb()}
    try:
        with open(names[2], "x") as f:
            json.dump(report, f, indent=1)
    except OSError as e:
        report["result"], code = f"writing failed: {e}", 2
    return report, code


def peak_memory_mb():
    with open("/proc/self/status") as f:
        return round(next(int(x.split()[1]) for x in f if x.startswith("VmHWM")) / 1024, 1)


# ---- what is in a FILE ----

def load(path):
    """(time of arrival ns, sequence number) of every packet from the radio, and the times of the start packets."""
    import numpy as np
    dtype = np.dtype([("ns", "<u8"), ("head", "u1", 4), ("seq", ">u4"), ("rest", "u1", SIZE - 8)])
    ns, seq = [np.empty(0, np.int64)], [np.empty(0, np.uint32)]
    with open(path, "rb") as f:
        while True:
            block = np.fromfile(f, dtype, 4096)         # a record cut short at the end is left out
            if not len(block):
                break
            ns.append(block["ns"].astype(np.int64))
            seq.append(block["seq"].astype(np.uint32))
    starts = []
    if os.path.exists(path + ".tx"):
        with open(path + ".tx", "rb") as f:
            data = f.read()
        starts = [n for n, flag, kind, _ in RECORD_TX.iter_unpack(data[:len(data) - len(data) % RECORD_TX.size])
                  if kind == START_STOP and flag & 1]
    return np.concatenate(ns), np.concatenate(seq), starts


def sessions(ns, seq, starts, least=10):
    """[(first, end)] indices of the sessions: a new one after a start packet, or where the numbers begin again."""
    import numpy as np
    if not len(ns):
        return []
    back = (np.diff(seq.astype(np.int64)) - 1) % 2**32 >= 2**31
    again = back & ((seq[1:] < 64) | (np.diff(ns) > 2 * 10**8))
    cuts = {0, len(ns), *(int(i) + 1 for i in np.flatnonzero(again))}
    cuts.update(int(np.searchsorted(ns, s)) for s in starts)
    cuts = sorted(cuts)
    return [(a, b) for a, b in zip(cuts, cuts[1:]) if b - a >= least]


def timeline(seq):
    """(keep, position): position is each kept packet's number in the session, lost packets counted. A packet that is
    older than one before it, or comes twice, is not kept."""
    import numpy as np
    step = np.diff(seq.astype(np.int64), prepend=int(seq[0]) - 1) % 2**32
    if (step >= 1).all() and (step < 2**31).all():
        return np.ones(len(seq), bool), np.cumsum(step) - 1
    keep, position = np.zeros(len(seq), bool), np.zeros(len(seq), np.int64)
    expected, at = int(seq[0]), 0
    for i, s in enumerate(seq.tolist()):
        lost = (s - expected) % 2**32
        if lost >= 2**31:
            continue
        at += lost
        keep[i], position[i] = True, at
        at, expected = at + 1, (s + 1) % 2**32
    return keep, position[keep]


def decode(packets):
    """(n, 1032) bytes of data packets to (126 n, 2) 24-bit I and Q in int32, as rb_rx.py decodes them."""
    import numpy as np
    raw = np.concatenate([packets[:, 16:520], packets[:, 528:1032]], axis=1).reshape(-1, 8)
    v = raw[:, 0:6:3].astype("<i4") << 16 | raw[:, 1:6:3].astype("<i4") << 8 | raw[:, 2:6:3]
    return v - ((v & 0x800000) << 1)


class TapSource:
    """One session of a FILE as a source of rx_record.py, with the times at which it was recorded."""
    rate, format, mirrored, live, audio_offset_hz = RATE, "cs24_32", True, False, 0

    def __init__(self, path, first, end, ns, seq, info):
        self.path, self.first, self.info = path, first, info
        self.keep, self.position = timeline(seq[first:end])
        self.ns, self.total = ns[first:end], end - first

    def run(self, emit, stop):
        import numpy as np
        feed = emit.__self__                # its queue takes our times; emit() would use those of now
        dtype = np.dtype([("ns", "<u8"), ("p", "u1", SIZE)])
        done, kept, expected = 0, 0, 0
        with open(self.path, "rb") as f:
            f.seek(self.first * RECORD)
            while done < self.total and not stop.why:
                block = np.fromfile(f, dtype, min(381, self.total - done))         # about a second
                keep = self.keep[done:done + len(block)]
                done += len(block)
                p, ns = block["p"][keep], block["ns"][keep]
                if not len(p):
                    continue
                at = self.position[kept:kept + len(p)]
                kept += len(p)
                gap = np.diff(at, prepend=expected - 1) - 1
                expected = int(at[-1]) + 1
                edges = sorted({0, len(p), *np.flatnonzero(gap).tolist()})
                for a, b in zip(edges, edges[1:]):
                    wall = int(ns[b - 1]) / 1e9
                    feed.queue.put((decode(p[a:b]), int(gap[a]) * PACKET, "packets lost" if gap[a] else None, wall, wall))


def convert(path, directory, gain_db=0.0, log=lambda text: None):
    """(report, exit code)"""
    import rx_record
    ns, seq, starts = load(path)
    found = sessions(ns, seq, starts)
    if not found:
        return {"result": "no session in the file"}, 2
    os.makedirs(directory, exist_ok=True)
    if any(n.endswith((".cs24_32", ".wav", ".part")) for n in os.listdir(directory)):
        return {"result": f"refused: {directory} holds a recording"}, 2
    first, end = found[-1]
    info = {"type": "rb_tap", "sessions_found": len(found), "packets": end - first}
    source = TapSource(path, first, end, ns, seq, info)
    info["missing_packets"] = int(source.position[-1] + 1 - len(source.position))
    report, code = rx_record.record(source, directory, rx_record.Stop(), audio=True, gain_db=gain_db,
                                    min_free=STOP_FREE, buffer_seconds=2, log=log)
    return {**report, "sessions_found": len(found)}, code


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = a.add_subparsers(dest="what", required=True)
    r = sub.add_parser("record")
    r.add_argument("--out", required=True)
    r.add_argument("--port", type=int, default=1024, help="port of the radio's host program")
    r.add_argument("--seconds", type=float, help="end after this long")
    c = sub.add_parser("convert")
    c.add_argument("file")
    c.add_argument("outdir")
    c.add_argument("--audio-gain-db", type=float, default=0.0)
    args = a.parse_args(argv)
    say = lambda text: print(f"rb_tap: {text}", file=sys.stderr, flush=True)

    if args.what == "convert":
        try:
            report, code = convert(args.file, args.outdir, args.audio_gain_db, say)
        except OSError as e:
            report, code = {"result": str(e)}, 2
    else:
        normal_priority()
        stop = Stop()
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, lambda n, _: setattr(stop, "why", signal.Signals(n).name))
        try:
            sock = open_socket()
            drop_privileges()
            with sock:
                report, code = record(sock, os.path.abspath(args.out), args.port, args.seconds, stop,
                                      ready=lambda: say("recording"))           # self_record.py waits for this line
        except PermissionError as e:
            report, code = {"result": f"refused: {e}; recording needs root or CAP_NET_RAW"}, 2
        except OSError as e:
            report, code = {"result": str(e)}, 2
    print(json.dumps(report), flush=True)
    if code:
        say(report["result"])
    return code


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
