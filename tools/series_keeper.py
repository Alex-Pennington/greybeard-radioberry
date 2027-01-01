#!/usr/bin/env python3
"""Copy each hour of self_series.py to a store, look for losses in it, write the receipt without which no next hour begins,
then decode it. Runs on a computer that can log in to the Pi and to the store. docs/SELF_SERIES.md.

    series_keeper.py --pi USER@HOST --pi-dir DIR --store USER@HOST --store-dir DIR --store-tools DIR [--bundle DIR --set DIR]

Without --pi or --store, that folder is on this computer. --store-tools is this tools folder on the store. --bundle is the
decoder, --set the folder with MODE.wav, MODE.bin and MODE.json, both on the store. Without them nothing is decoded, and an
hour with a dip is never called clean, because the dip cannot be compared with the sent file.

It never keys anything and deletes nothing on the Pi. It copies only while nothing transmits there. Its memory is in the two
folders, so it can be stopped and started at any time.

On the store, DIR/NAME holds the folder of the hour with tap.bin.zst in place of tap.bin, verdict.json and decode.json.
If the verdict is not "clean", everything stays as it was copied.

Exit codes: 0 done (--once), 1 interrupted, or --once met a trouble, 2 refused.
"""
import argparse
import contextlib
import datetime
import fcntl
import json
import math
import os
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=4"]
NICE = ["nice", "-n", "15"]
POLL_S = 30
COPIES = 3                          # tries for one hour whose SHA-256 is wrong
STALL_MS = 12                       # between two packets of the radio; the longest in run 4 was 8.1
DIP_DB = 20                         # 1 ms windows, below the median
OWN_DB = 10                         # a dip is the signal's own if the sent file is less than this much louder there
NOISE_DB = 25                       # the noise must be this far below the signal, or a fall of DIP_DB cannot be seen
WAITING = 2                         # more clean hours than this without their decode: no further receipt
START_S = 0.5                       # not looked at for dips
LENGTH_S = 0.06                     # the time on the air against the length of the file
AUDIO_PEAK_DBFS = -12
NO_RESULT = "the decoder gave no result"
MAX_COMPARED = 200                  # more dips than this are not compared one by one


class Trouble(Exception):
    """Told, and tried again later."""


# ---- on the store: series_keeper.py at-store OP ... ----

def sha256(stream):
    import hashlib
    h = hashlib.sha256()
    while b := stream.read(1 << 20):
        h.update(b)
    return h.hexdigest()


def sha256_read_back(path):
    """From the disk, not from memory."""
    with open(path, "rb") as f:
        os.fsync(f.fileno())
        os.posix_fadvise(f.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
        return sha256(f)


def load(path):
    try:
        return json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None


def save(path, record):
    import rb_play
    rb_play.write_json(str(path), record)


def at_store_look(store):
    store.mkdir(parents=True, exist_ok=True)
    found = {}
    for f in sorted(store.glob("self-*")):
        if f.is_dir() and not f.name.endswith(".partial"):
            found[f.name] = {"verdict": load(f / "verdict.json"), "packed": not (f / "tap.bin").exists(),
                             "decode": load(f / "decode.json"), "converted": (f / "converted").exists(),
                             "failed": load(f / "failed.json")}
    return {"free": shutil.disk_usage(store).free, "hours": found}


def at_store_begin(partial):
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    return {}


def at_store_check(partial, name):
    """The copy is partial/NAME. It gets its place in the store only if tap.bin, read back, has the SHA-256 of tap.bin.json."""
    copy = partial / name
    found, wanted = sha256_read_back(copy / "tap.bin"), (load(copy / "tap.bin.json") or {}).get("sha256")
    if found == wanted:
        save(copy / "copied.json", {"sha256": found})
        os.rename(copy, partial.parent / name)
        partial.rmdir()
    return {"sha256": found, "right": found == wanted}


def at_store_judge(folder, signals):
    """A recording that makes no sense is not clean. A full disk or too little memory here says nothing about the hour: there is
    no verdict then, and it is tried again."""
    import tone_check
    figures = {}
    try:
        why = judge(folder, signals, figures)
    except (ValueError, LookupError, TypeError, ArithmeticError, tone_check.Refused) as e:
        why = [f"could not be judged: {e!r}"]
    verdict = {"name": folder.name, "sha256": load(folder / "copied.json")["sha256"], "verdict": "; ".join(why) or "clean",
               "figures": figures, "utc": utc()}
    save(folder / "verdict.json", verdict)
    return verdict


def at_store_pack(folder):
    """tap.bin becomes tap.bin.zst. It is deleted only after the packed file, unpacked again, has given its SHA-256."""
    raw, part, packed = folder / "tap.bin", folder / "tap.bin.zst.part", folder / "tap.bin.zst"
    if packed.exists():                     # it got this name only after the look below. tap.bin is then what a decode that
        raw.unlink(missing_ok=True)         # was cut off has unpacked, perhaps only half of it
        return {}
    subprocess.run(["zstd", "-3", "-q", "-f", str(raw), "-o", str(part)], check=True)
    with open(part, "rb") as f:
        os.fsync(f.fileno())
    with subprocess.Popen(["zstd", "-dcq", str(part)], stdout=subprocess.PIPE) as p:
        found = sha256(p.stdout)
    if p.returncode or found != load(folder / "copied.json")["sha256"]:
        raise RuntimeError("tap.bin.zst does not give tap.bin again. tap.bin stays")
    size = raw.stat().st_size
    os.replace(part, packed)
    raw.unlink()
    return {"packed_share": round(packed.stat().st_size / size, 3)}


def at_store_decode(folder, bundle, signals):
    """One line of hours_decode.py, exact or not. No result, for example without enough memory, is an error and not a verdict."""
    audio, work = folder / "converted" / "audio.wav", folder / "decoded"
    if not (folder / "converted").exists():         # cleaned by a keeper that had no --bundle
        subprocess.run(["zstd", "-dqf", str(folder / "tap.bin.zst"), "-o", str(folder / "tap.bin")], check=True)
        convert(folder)
        (folder / "tap.bin").unlink()
    join_audio(folder / "converted", audio)
    shutil.rmtree(work, ignore_errors=True)
    mode = Path(load(folder / "run.json")["file"]).stem
    r = subprocess.run([sys.executable, "-I", str(HERE / "hours_decode.py"), str(bundle), str(signals / f"{mode}.json"), str(audio),
                        str(work)], stdin=subprocess.DEVNULL, capture_output=True, text=True, env={**os.environ, "TMPDIR": str(folder)})
    said = (r.stdout.strip().splitlines() or r.stderr.strip().splitlines() or ["it said nothing"])[-1]
    # 75L with a loss of RF ends hours_decode.py like this (docs/hours21-decode): the receiver found no message.
    nothing = r.returncode == 1 and said.startswith("KeyError: 'mode_decoded'")
    if not (r.returncode == 0 and said.startswith("EXACT")) and not (r.returncode == 1 and said.startswith("NOT EXACT")) and not nothing:
        raise RuntimeError(f"{NO_RESULT} (exit code {r.returncode}): {said}")
    result = {"exact": r.returncode == 0, "line": f"no message was found ({said})" if nothing else said, "utc": utc()}
    save(folder / "decode.json", result)
    return result


def at_store_clean(folder):
    shutil.rmtree(folder / "converted", ignore_errors=True)
    return {}


def at_store(argv):
    """Prints one JSON line. One at a time for each store: after a lost connection the one before may still be at work."""
    op, first, *rest = argv
    if op == "look":
        print(json.dumps(at_store_look(Path(first))))
        return 0
    folder, rest = Path(first), [Path(x) for x in rest]
    with open(folder.parent / ".at-store.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("the store still works on the step before") from None
        if op == "status":
            save(folder, json.load(sys.stdin))
            result = {}
        else:
            keep = remembered(folder) if op in ("pack", "decode") else contextlib.nullcontext()
            with keep:
                result = {"begin": at_store_begin, "check": lambda p, n: at_store_check(p, str(n)), "pack": at_store_pack, "clean": at_store_clean,
                          "judge": lambda f, s=None: at_store_judge(f, s), "decode": at_store_decode}[op](folder, *rest)
    print(json.dumps(result))
    return 0


@contextlib.contextmanager
def remembered(folder):
    """A failure of pack or decode stays in failed.json until the step has gone well, also for the next start of the keeper."""
    try:
        yield
    except Exception as e:
        with contextlib.suppress(OSError):          # the disk may be full
            save(folder / "failed.json", {"why": str(e), "utc": utc()})
        raise
    (folder / "failed.json").unlink(missing_ok=True)


# ---- is the hour clean? ----

def player_log(folder):
    return [load(f) for f in folder.glob("rb_play_*.json")][0]


def convert(folder):
    """tap.bin to folder/converted: I/Q and audio. The folder gets its name when it is whole."""
    import rb_tap
    part = folder / "converted.part"
    for f in (part, folder / "converted"):
        shutil.rmtree(f, ignore_errors=True)
    report, code = rb_tap.convert(str(folder / "tap.bin"), str(part), audio_gain(load(folder / "run.json"), player_log(folder)))
    if code:
        raise RuntimeError(f"rb_tap.py convert: {report['result']}")
    os.rename(part, folder / "converted")
    return report


def judge(folder, signals, figures):
    """Reasons why this hour is not clean. figures gets what was measured."""
    import numpy as np

    import rb_tap
    import tone_check
    why, tap, player = [], load(folder / "tap.bin.json"), player_log(folder)

    ns, seq, starts = rb_tap.load(str(folder / "tap.bin"))
    first, end = rb_tap.sessions(ns, seq, starts)[-1]
    keep, position = rb_tap.timeline(seq[first:end])
    ns = ns[first:end][keep]
    figures["missing_packets"] = int(position[-1] + 1 - len(position))
    figures["dropped_packets"] = tap["dropped_in_queue"] + tap["kernel_drops"]
    if figures["missing_packets"] or figures["dropped_packets"]:
        why.append(f"{figures['missing_packets']} packets missing, {figures['dropped_packets']} dropped by the tap")

    report = convert(folder)
    rec = tone_check.Recording(str(folder / "converted"))
    power, clipped, _ = tone_check.levels(rec)
    level = tone_check.db(power)
    figures.update(gaps=report["gap_count"], clipped=clipped, audio_clipped=report["audio_clipped_samples"])
    if figures["gaps"]:
        why.append(f"{figures['gaps']} gaps")
    if clipped or figures["audio_clipped"]:
        why.append(f"clipped samples: {clipped} in the I/Q, {figures['audio_clipped']} in the audio")

    loud = float(np.median(level[level > np.percentile(level, 99) - 15]))
    on = np.flatnonzero(level > loud - 10)
    begin, stop = int(on[0]), int(on[-1]) + 1                       # ms
    length = player["file_samples"] / tone_check.RATE
    figures.update(on_air_s=round((stop - begin) / 1000, 3), file_s=round(length, 3), median_dbfs=round(loud, 1))
    if abs((stop - begin) / 1000 - length) > LENGTH_S:
        why.append(f"{figures['on_air_s']} s on the air for a file of {figures['file_s']} s")

    # A packet holds 126 samples. Its time of arrival is looked at from the first to the last with signal.
    a, b = np.searchsorted(position * 126, [begin * 48, stop * 48])
    waits = np.diff(ns[a:b]) / 1e6
    figures["longest_wait_ms"] = round(float(waits.max()), 1)
    if stalls := np.flatnonzero(waits > STALL_MS).tolist():
        figures["stalls"] = len(stalls)
        why.append(f"{len(stalls)} waits of more than {STALL_MS} ms for a packet, the first at "
                   f"{position[a + stalls[0]] * 126 / tone_check.RATE:.3f} s, the longest {figures['longest_wait_ms']} ms")

    low = begin + int(START_S * 1000)
    median = float(np.median(level[low:stop]))
    dips = [(low + i, low + j) for i, j in tone_check.runs(level[low:stop - 1] < median - DIP_DB)]
    wav = signals and signals / load(folder / "run.json")["file"]
    # The noise just before the signal, without the last 20 ms: the filter's start is there.
    noise = float(np.median(level[:begin - 20])) if begin >= 120 else None
    if noise is None:
        why.append("there is no noise before the signal to compare it with")
    else:
        figures["noise_dbfs"] = round(noise, 1)
        if not median - noise >= NOISE_DB:
            why.append(f"the noise before the signal is only {median - noise:.1f} dB below it, less than {NOISE_DB}: a loss could not be seen")
    lost = [d for n, d in enumerate(dips) if n >= MAX_COMPARED or not wav or not own_dip(rec, level, median, d, wav, begin)]
    figures.update(dips=len(dips), dips_of_the_signal=len(dips) - len(lost), deepest_db=round(float(level[low:stop - 1].min()) - median, 1))
    if lost:
        i, j = lost[0]
        why.append(f"{len(lost)} falls of the level by more than {DIP_DB} dB, the first at {i / 1000:.3f} s for {j - i} ms" +
                   ("" if wav else " (not compared with the sent file: no --set)"))
    return why


def own_dip(rec, level, median, dip, wav, begin):
    """Does the sent file have this dip too? The 256QAM signals come within 0.7 dB of the limit by themselves (docs). The same
    piece of the sent file goes through the player's filter, is laid on the recording by correlation, and is compared window by
    window. A loss is a window in which the recording is low and the sent signal is not."""
    import numpy as np

    import rb_play
    import tone_check
    ms, half, slack = tone_check.MS, 500, 200                       # ms: a second around the dip, and what the two may be apart
    a = max(begin, dip[0] - half)
    b = min(len(level), dip[1] + half)
    source = rb_play.Source(str(wav))
    try:
        i, j = max(0, (a - begin - slack) * ms), min(source.frames, (b - begin + slack) * ms)
        source.f.seek(source.data_at + i * source.width)
        x = np.frombuffer(source.f.read((j - i) * source.width), f"<i{source.width}") / 2 ** (8 * source.width - 1)
    finally:
        source.f.close()
    sent = np.concatenate(list(rb_play.analytic(x[k:k + rb_play.BLOCK] for k in range(0, len(x), rb_play.BLOCK))))
    got = rec.read(a * ms, b * ms)
    n = 1 << (len(sent) + len(got)).bit_length()
    match = np.abs(np.fft.ifft(np.fft.fft(sent, n) * np.conj(np.fft.fft(got, n))))[:len(sent)]
    at = int(np.argmax(match))
    here = sent[at:at + len(got)]
    if len(here) < len(got) or match[at] < 0.7 * np.linalg.norm(here) * np.linalg.norm(got):
        return False                                                # not the same signal: nothing excuses the dip
    power = np.concatenate([[0], np.cumsum(np.abs(sent) ** 2)])
    windows = np.arange(dip[0] - a, dip[1] - a) * ms + at
    # Aligned to a sample or so: the lowest of the neighbouring windows.
    lowest = np.min([(power[np.clip(windows + s + ms, 0, len(sent))] - power[np.clip(windows + s, 0, len(sent))]) / ms for s in range(-4, 5)], axis=0)
    usual = np.median(np.abs(here[:len(here) // ms * ms].reshape(-1, ms) ** 2).mean(axis=1))
    return bool((tone_check.db(lowest / usual) - (level[dip[0]:dip[1]] - median) < OWN_DB).all())


def audio_gain(run, player):
    """dB that bring the peaks of the audio to AUDIO_PEAK_DBFS. At 0 dB the peaks of run 4 used 5 of the 16 bits, which is
    enough for 600S and not for 256QAM."""
    keyed = run.get("level_keyed_dbfs")
    if keyed is None:                               # a rehearsal
        return 0.0
    return max(0.0, round(AUDIO_PEAK_DBFS - keyed - 20 * math.log10(player["file_peak"] / player["file_rms"])))


def join_audio(folder, out):
    """The audio files of rb_tap.py convert in one, samples unchanged."""
    import wave
    parts = sorted(((json.loads(f.read_text()), f.with_suffix("")) for f in folder.glob("rx-*.wav.json")), key=lambda p: p[0]["first_sample"])
    if not parts:
        raise RuntimeError("the converted audio is gone")
    at = 0
    with wave.open(f"{out}.part", "wb") as w:
        w.setparams((1, 2, 48000, 0, "NONE", ""))
        for side, path in parts:
            if side["first_sample"] != at:
                raise RuntimeError(f"{path.name}: a file is missing before it")
            with wave.open(str(path)) as r:
                while data := r.readframes(1 << 20):
                    w.writeframes(data)
                    at += len(data) // 2
    os.replace(f"{out}.part", out)


# ---- on the Pi: a few lines for its own Python, so that nothing has to be installed there ----

ON_PI = r"""
import json, os, subprocess, sys, time
op, d = sys.argv[1:3]
def read(*p):
    try:
        with open(os.path.join(d, *p)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
def put(name, data):
    path = os.path.join(d, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + ".tmp", "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)
def busy():
    # What would be disturbed: a program that keys, or a timer that says that one may still be keyed.
    found = []
    for pid in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                words = f.read().decode(errors="replace").split("\0")
        except OSError:
            continue
        names = {os.path.basename(w) for w in words} & {"rb_play.py", "rb_tx_load.py", "self_record.py"}
        if names and "--monitor" not in words:
            found.append(f"{names.pop()} runs")
    r = subprocess.run(["systemctl", "list-units", "--type=timer", "--state=active", "--no-legend", "--plain", "self-*"],
                       capture_output=True, text=True, timeout=20)
    if r.returncode:
        found.append("the timers are not known")
    return found + [f"{line.split()[0]} is armed" for line in r.stdout.splitlines() if line.strip()]
if op == "look":
    hours = []
    for name in sorted(os.listdir(d)):
        run = read(name, "run.json") if name.startswith("self-") else None
        if run and run.get("file") != "tone shot" and "ended" in run and run.get("exit_code") == 0:
            hours.append({"name": name, "receipt": read("receipt", name + ".json") is not None, "counted": bool(read("counted", name + ".json")),
                          "refused": bool(read("not-counted", name + ".json")), "decoded": read("decoded", name + ".json") is not None,
                          "tap": os.path.exists(os.path.join(d, name, "tap.bin"))})
    now = read("now.json") or {}
    print(json.dumps({"hours": hours, "busy": busy(), "doing": now.get("doing"), "mode": now.get("mode"),
                      "quiet_s": max(0, (now.get("until") or 0) - time.time())}))
else:
    data = sys.stdin.buffer.read()
    if len(data) != int(sys.argv[4]):
        sys.exit("the connection broke: nothing was written")
    if op == "stop":
        try:
            with open(os.path.join(d, "STOP"), "rb") as f:
                before = f.read()
        except FileNotFoundError:
            before = b""
        data = before if data in before else before + (b"\n" if before and not before.endswith(b"\n") else b"") + data
    put(sys.argv[3], data)
    print("{}")
"""


# ---- the keeper ----

def utc():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def say(text):
    print(f"{datetime.datetime.now(datetime.timezone.utc):%H:%M:%S} {text}", flush=True)


class Place:
    """A computer that ssh reaches, or this one."""

    def __init__(self, what, host):
        self.what, self.host = what, host

    def command(self, argv):
        return [*SSH, self.host, shlex.join(argv)] if self.host else argv

    def ask(self, argv, data=b"", seconds=120):
        """The JSON object in its last line."""
        try:
            r = subprocess.run(self.command(argv), input=data, capture_output=True, timeout=seconds)
            if r.returncode:
                raise Trouble(f"{self.what}: {(r.stderr.decode(errors='replace').strip().splitlines() or ['no message'])[-1]} "
                              f"(exit code {r.returncode})")
            return json.loads(r.stdout.splitlines()[-1])
        except (OSError, ValueError, IndexError, subprocess.TimeoutExpired) as e:
            raise Trouble(f"{self.what}: {e!r}") from e


class Keeper:
    def __init__(self, a):
        self.a, self.pi, self.store = a, Place("the Pi", a.pi), Place("the store", a.store)
        self.quiet_until, self.wrong, self.failed = 0.0, {}, {}
        self.status = {"error": None}

    def on_pi(self, op, *args, data=b""):
        return self.pi.ask(["python3", "-c", ON_PI, op, self.a.pi_dir, *args, *([str(len(data))] if op != "look" else [])], data)

    def on_store(self, op, *args, data=b"", seconds=300):
        return self.store.ask([*NICE, "python3", f"{self.a.store_tools}/series_keeper.py", "at-store", op, *map(str, args)], data, seconds)

    def folder(self, name):
        return f"{self.a.store_dir}/{name}"

    # ---- one hour ----

    def copy(self, name):
        """The whole folder, in one stream from the Pi to the store. An attempt that breaks leaves only NAME.partial."""
        partial = self.folder(f"{name}.partial")
        self.on_store("begin", partial)
        say(f"{name}: copying")
        out = subprocess.Popen(self.pi.command([*NICE, "tar", "-C", self.a.pi_dir, "-cf", "-", name]), stdin=subprocess.DEVNULL,
                               stdout=subprocess.PIPE)
        try:
            into = subprocess.Popen(self.store.command(["tar", "-C", partial, "-xf", "-"]), stdin=out.stdout)
            out.stdout.close()                      # so that the Pi's side ends if the store's does
            try:
                codes = into.wait(self.a.copy_hours * 3600), out.wait(60)
            except subprocess.TimeoutExpired:
                raise Trouble(f"{name}: the copy did not end") from None
            finally:
                into.kill()
                into.wait()
        finally:
            out.kill()
            out.wait()
        if any(codes):
            raise Trouble(f"{name}: the copy broke off (exit codes {codes}). It begins again")
        found = self.on_store("check", partial, name, seconds=1800)
        if not found["right"]:
            self.wrong[name] = self.wrong.get(name, 0) + 1
            if self.wrong[name] >= COPIES:
                self.receipt(name, {"name": name, "sha256": found["sha256"], "utc": utc(),
                                    "verdict": f"the copy had another SHA-256 than tap.bin.json {COPIES} times: is the file on the Pi damaged?"})
            raise Trouble(f"{name}: the copy has another SHA-256 than tap.bin.json. It begins again")

    def receipt(self, name, verdict):
        self.on_pi("put", f"receipt/{name}.json", data=json.dumps(verdict, indent=1).encode())
        say(f"{name}: receipt written: {verdict['verdict']}")

    def receive(self, name, pi, store):
        """Copy, judge, receipt. Each step is left out if it is done already."""
        known = store["hours"].get(name)
        if known is None:
            if pi["busy"]:
                raise Trouble(f"{name} waits: {', '.join(pi['busy'])} on the Pi")
            if store["free"] < self.a.store_free_gb * 1e9:
                raise Trouble(f"{name} waits, and there is no receipt: {store['free'] / 1e9:.1f} GB free on the store, the limit is "
                              f"{self.a.store_free_gb:g}")
            self.copy(name)
        verdict = known and known["verdict"]
        if not verdict:
            say(f"{name}: looking for losses")
            verdict = self.on_store("judge", self.folder(name), *([self.a.set] if self.a.set else []), seconds=3600)
        if verdict["verdict"] == "clean" and (why := self.behind(name, self.store_hours())):
            raise Trouble(f"{name} is clean, but there is no receipt for it: {why}")
        self.receipt(name, verdict)

    def behind(self, name, hours):
        """Why no further hour may be sent: the decoding of the hours before this one fails, or is too late. Or None."""
        waiting = [n for n, h in hours.items() if n != name and (h["verdict"] or {}).get("verdict") == "clean"
                   and (not h["packed"] or self.a.bundle and not h["decode"])]
        for n in waiting:
            if why := self.failed.get(n) or (hours[n]["failed"] or {}).get("why"):
                return f"{n} could not be packed or decoded: {why}"
        if len(waiting) > WAITING:
            return f"{len(waiting)} hours wait for their decode, more than {WAITING}"

    def finish(self, name, known):
        """After the receipt, while the next hour is sent: pack and decode. Returns what the decoder said, or None."""
        if not known["packed"]:
            say(f"{name}: packing")
            self.on_store("pack", self.folder(name), seconds=3600)
            known["packed"] = True
        if not known["decode"] and self.a.bundle:
            if NO_RESULT in self.failed.get(name, ""):
                raise Trouble(self.failed[name])    # not tried again before the next start of this program
            say(f"{name}: decoding")
            try:
                known["decode"] = self.on_store("decode", self.folder(name), self.a.bundle, self.a.set, seconds=6 * 3600)
            except Trouble as e:
                if NO_RESULT in str(e):             # and not only a lost connection
                    self.stop(f"{name} could not be decoded: {e}")
                raise
            known["converted"] = True
            say(f"{name}: {known['decode']['line']}")
        if known["converted"] and (known["decode"] or not self.a.bundle):
            self.on_store("clean", self.folder(name))

    def stop(self, why):
        self.on_pi("stop", "STOP", data=f"series_keeper.py: {why}\n".encode())
        say(f"STOP written on the Pi: {why}")

    def tell_decoded(self, name, result):
        """STOP comes first: if this is cut off between the two, both are done again."""
        if not result["exact"]:
            self.stop(f"{name} was not decoded exactly: {result['line']}")
        self.on_pi("put", f"decoded/{name}.json", data=json.dumps(result).encode())

    # ---- all of it ----

    def look(self):
        """Both computers. How long the Pi wants to be left alone is kept at once, whatever fails after it."""
        pi = self.on_pi("look")
        self.quiet_until = time.monotonic() + pi["quiet_s"]
        store = self.on_store("look", self.a.store_dir)
        self.note(pi, store)
        return pi, store

    def store_hours(self):
        return self.on_store("look", self.a.store_dir)["hours"]

    def turn(self):
        """Do what there is to do. The Pi is left alone while it says that an hour is on the air. What fails for one hour does
        not keep the others waiting; behind() sees to it that this does not go on for long."""
        if time.monotonic() < self.quiet_until:
            return
        troubles = []
        pi, store = self.look()
        # First what an earlier turn could not say, STOP above all. If that fails again, the turn ends here: no receipt.
        for hour in pi["hours"]:
            if not hour["decoded"] and (result := store["hours"].get(hour["name"], {}).get("decode")):
                self.tell_decoded(hour["name"], result)
        for hour in pi["hours"]:
            if not hour["receipt"] and not hour["refused"] and hour["tap"]:
                try:
                    self.receive(hour["name"], pi, store)
                except Trouble as e:
                    troubles.append(str(e))
        pi, store = self.look()
        there = {h["name"]: h for h in pi["hours"]}
        for name, known in store["hours"].items():
            if (known["verdict"] or {}).get("verdict") != "clean":
                continue
            try:
                self.finish(name, known)
                self.failed.pop(name, None)
            except Trouble as e:
                self.failed[name] = str(e)
                troubles.append(f"{name}: {e}")
            try:
                if known["decode"] and name in there and not there[name]["decoded"]:
                    self.tell_decoded(name, known["decode"])
            except Trouble as e:
                troubles.append(f"{name}: {e}")
        self.look()
        if troubles:
            raise Trouble("; ".join(troubles))

    def note(self, pi, store):
        verdicts = [h["verdict"] for h in store["hours"].values() if h["verdict"]]
        decoded = [h["decode"] for h in store["hours"].values() if h["decode"]]
        self.status.update(hours_counted=sum(h["counted"] for h in pi["hours"]), in_the_store=len(store["hours"]),
                           clean=sum(v["verdict"] == "clean" for v in verdicts), not_clean=sum(v["verdict"] != "clean" for v in verdicts),
                           decoded_exactly=sum(d["exact"] for d in decoded), decoded_not_exactly=sum(not d["exact"] for d in decoded),
                           not_decoded=dict(self.failed), store_free_gb=round(store["free"] / 1e9, 1), pi_doing=pi["doing"], pi_mode=pi["mode"])

    def report(self):
        """Printed when something changed, and in keeper-status.json on the store."""
        text = json.dumps(self.status)
        if text == getattr(self, "told", None):
            return
        self.told = text
        say(text)
        try:
            self.on_store("status", self.folder("keeper-status.json"), data=json.dumps({**self.status, "utc": utc()}).encode())
        except Trouble as e:
            say(f"no keeper-status.json: {e}")

    def go(self):
        while True:
            try:
                self.turn()
                self.status["error"] = None
            except Trouble as e:
                self.status["error"] = str(e)
            self.report()
            if self.a.once:
                return 1 if self.status["error"] else 0
            time.sleep(POLL_S)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["at-store"]:
        try:
            return at_store(argv[1:])
        except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as e:
            print(e, file=sys.stderr)
            return 3
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False)
    p.add_argument("--pi", metavar="USER@HOST")
    p.add_argument("--pi-dir", required=True, metavar="DIR", help="--out-dir of self_series.py")
    p.add_argument("--store", metavar="USER@HOST")
    p.add_argument("--store-dir", required=True, metavar="DIR")
    p.add_argument("--store-tools", metavar="DIR", default=str(HERE))
    p.add_argument("--bundle", metavar="DIR")
    p.add_argument("--set", metavar="DIR")
    p.add_argument("--store-free-gb", type=float, default=10, help="less than this free on the store: no copy and no receipt (default 10)")
    p.add_argument("--copy-hours", type=float, default=1, help="begin a copy again after this time (default 1)")
    p.add_argument("--once", action="store_true", help="do what there is to do now, then end")
    a = p.parse_args(argv)
    if a.bundle and not a.set:
        p.error("--bundle needs --set")
    for name in ("pi_dir", "store_dir", "store_tools", "bundle", "set"):
        if (getattr(a, name) or "").startswith("~"):
            p.error("give folders from / or from the home folder of that computer's user, without ~")
    lock = open(os.path.expanduser("~/.series_keeper.lock"), "a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("REFUSED: another series_keeper.py runs", file=sys.stderr)
        return 2
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    try:
        return Keeper(a).go()
    except KeyboardInterrupt:
        return 1


if __name__ == "__main__":
    sys.exit(main())
