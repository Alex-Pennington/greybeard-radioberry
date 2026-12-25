"""The Pi's side of the recorder on a second computer: hours_run.py --recorder-host. docs/HOURS_99.md.

Everything goes over ssh, to rec_host.py on that computer. Nothing here changes a setting of ssh."""
import hashlib
import json
import os
import select
import shlex
import subprocess
import time

from bench_run import Fault, Interrupted, say

SSH = ["ssh"]
# No password is ever asked for. A network break of 2 minutes is ridden out: ssh gives up after 9 x 15 s without an answer.
SSH_OPTIONS = ["-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8",
               "-o", "ControlMaster=no", "-o", "ControlPath=none"]
ALIVE_S = 10                # the runner sends a line this often while it records
SILENCE_S = 180             # without one for this long, the recorder host ends the recorder. Longer than ssh waits
ASK_S = 180
CLOCK_TRIES = 8
ENDING_S = SILENCE_S + 90   # wait this long for a recorder that lost its runner to end


class Link:
    def __init__(self, host, tools, folder, stopped):
        """stopped: returns the name of a signal that came, or None."""
        self.host, self.tools, self.folder, self.stopped = host, tools, folder, stopped

    def command(self, what, *args):
        remote = ["python3", f"{self.tools}/rec_host.py", what, *args]
        return [*SSH, *SSH_OPTIONS, "--", self.host, shlex.join(remote)]

    def failed(self, what, code, err):
        text = err.decode(errors="replace").strip().splitlines()
        return Fault(f"the recorder host: \"{what}\" failed with exit code {code}: {text[-1] if text else 'no message'}")

    def ask(self, what, *args):
        try:
            r = subprocess.run(self.command(what, *args), stdin=subprocess.DEVNULL, capture_output=True, timeout=ASK_S,
                               start_new_session=True)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise Fault(f"the recorder host: \"{what}\" failed: {e}") from e
        if r.returncode:
            raise self.failed(what, r.returncode, r.stderr)
        return r.stdout

    def told(self, what, *args):
        try:
            return json.loads(self.ask(what, *args))
        except ValueError as e:
            raise Fault(f"the recorder host: no usable answer to \"{what}\": {e}") from e

    def check(self):
        return self.told("check", self.folder)

    def clock(self):
        """{offset_s: the recorder host's clock less this one, uncertainty_s: half of the shortest round trip}."""
        p = subprocess.Popen(self.command("clock"), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             bufsize=0, start_new_session=True)

        def line():
            if not select.select([p.stdout], [], [], 60)[0]:
                raise ValueError("no answer in 60 s")
            return p.stdout.readline()
        try:
            if line() != b"ready\n":
                raise ValueError("it did not start")
            found = []
            for _ in range(CLOCK_TRIES):
                sent = time.time()
                p.stdin.write(b"?\n")
                there = float(line())
                back = time.time()
                found.append(((back - sent) / 2, there - (sent + back) / 2))
        except (OSError, ValueError) as e:
            raise Fault(f"the clock of the recorder host cannot be read: {e}") from e
        finally:
            p.stdin.close()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
            p.stdout.close()
        half, offset = min(found)
        return {"offset_s": round(offset, 6), "uncertainty_s": round(half, 6)}

    def record(self, name, options, log):
        """The recorder, as a process: it ends when the recorder does, with its exit code, or with 255 if ssh is lost."""
        return subprocess.Popen(self.command("record", self.folder, name, str(SILENCE_S), *options), stdin=subprocess.PIPE,
                                stdout=log, stderr=log, bufsize=0, start_new_session=True)

    def get(self, name, file, path):
        with open(path, "wb") as f:
            p = subprocess.Popen(self.command("get", self.folder, name, file), stdin=subprocess.DEVNULL, stdout=f,
                                 stderr=subprocess.PIPE, start_new_session=True)
            try:
                while True:
                    if s := self.stopped():
                        raise Interrupted(s)
                    try:
                        _, err = p.communicate(timeout=0.2)
                        break
                    except subprocess.TimeoutExpired:
                        pass
            finally:
                if p.poll() is None:
                    p.kill()
                    p.communicate()
            os.fsync(f.fileno())
        if p.returncode:
            raise self.failed("get", p.returncode, err)

    def wait_for_end(self, name):
        end, told = time.monotonic() + ENDING_S, False
        while (info := self.told("list", self.folder, name))["recording"]:
            if s := self.stopped():
                raise Interrupted(s)
            if time.monotonic() > end:
                raise Fault(f"the recorder host still records {name}")
            if not told:
                say(f"the recorder host still records {name}; waiting for it to end")
                told = True
            time.sleep(1)
        return info["files"]


def right(path, sidecar):
    try:
        with open(path, "rb") as f:
            return hashlib.file_digest(f, "sha256").hexdigest() == json.loads(sidecar.read_text())["sha256"]
    except (OSError, ValueError, KeyError, TypeError):
        return False


def fetch(link, folder, marker):
    """Copy the recording of this hour from the recorder host into its folder, check it, and only then delete it there.
    The run report appears in the folder last. The marker stays until nothing is left to do."""
    name = folder.name
    files = link.wait_for_end(name)
    if files is None:
        if json.loads(marker.read_text()).get("recorded") and not any(folder.glob("rx-*-run.json")):
            raise Fault(f"the recorder host has no folder {name}, but it recorded one. Are --recorder-host and --recorder-dir the "
                        f"ones of that run? To give the recording up, delete {marker}")
        marker.unlink()
        return
    clock = folder / "clock.json"
    if clock.exists() and "after" not in (clocks := json.loads(clock.read_text())):
        write(clock, {**clocks, "after": link.clock()})

    def copy(file):
        part = folder / (file + ".part")
        link.get(name, file, part)
        if part.stat().st_size != files[file]:
            raise Fault(f"{name}: {file} came with {part.stat().st_size} bytes of {files[file]}")
        return part

    closed = sorted(f for f in files if not f.endswith(".part"))
    reports = [f for f in closed if f.endswith("-run.json")]
    data = [f for f in closed if not f.endswith(".json") and f != "recorder.log"]
    try:
        say(f"fetching {name} from the recorder host: {sum(files[f] for f in closed) / 1e9:.2f} GB")
        for file in closed:
            here = folder / file
            if file in reports or file in data and right(here, folder / (file + ".json")):
                continue
            os.replace(copy(file), here)
        verified = []
        for file in data:
            sidecar = folder / (file + ".json")
            if not sidecar.exists():
                continue                                    # not closed: it stays there
            if not right(folder / file, sidecar):
                (folder / file).unlink()
                sidecar.unlink()
                raise Fault(f"{name}: {file} does not have the SHA-256 of its sidecar")
            verified.append(file)
        kept = [f for f in files if f.endswith(".part") or f in data and f not in verified]
        if kept:
            kept, reports = kept + reports, []      # a run report must not stand for files that are not here
        for file in reports:
            if not (folder / file).exists():
                part = copy(file)
                json.loads(part.read_text())
                os.replace(part, folder / file)             # last: the folder is now complete
        link.ask("delete", link.folder, name, *[f for f in files if f not in kept])
    except (Fault, OSError, ValueError) as e:
        raise Fault(f"{name} is not fetched whole: {e}. What is not deleted stays on the recorder host; the same command fetches it") from e
    if kept:
        say(f"{name}: the recorder did not close these files; they stay on the recorder host: {' '.join(kept)}")
    marker.unlink()


def write(path, value):
    part = path.with_name(f".{path.name}.part")
    part.write_text(json.dumps(value, indent=1) + "\n")
    os.replace(part, path)
