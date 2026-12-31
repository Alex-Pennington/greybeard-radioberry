#!/usr/bin/env python3
"""Look through a recording of a constant tone for dips, phase steps and lost samples. Offline; uses no radio.

    tone_check.py OUTDIR [--tone 1233] [--tap FILE]      the files of rb_tap.py convert (or rx_record.py, cs24_32)
    tone_check.py RAW [--tone 1233]                      a file of rb_tx_load.py, with RAW.json

Prints one JSON object. The default tone is not 1000 Hz: a loss of 3072 samples, which is what the radio drops when
its transmit buffer is full, is exactly 64 cycles of 1000 Hz and would leave no phase step.
Levels: 0 dBFS is a complex tone of magnitude 2^23. Times: seconds from the first sample of the recording.
--tap needs the FILE of rb_tap.py from which OUTDIR was converted.
"""
import argparse
import datetime
import glob
import json
import os
import re
import sys

import numpy as np

RATE = 48000
FULL = 2**23
MS = 48                         # samples
WINDOW = 480                    # 10 ms
CHUNK = 1000 * WINDOW           # read at a time, 10 s
EDGE_S = 0.1                    # left out at each end of the signal: fades and filters
DIP_DB = 20
DIP_DB_ON = 20                  # for the on-air time, apart from the dips
STEP_RAD = 0.26
SPAN = 20                       # windows on each side that give a step its size
NEAR = 50.0                     # Hz: the tone and its narrow surroundings, left out of the noise
BAND = (300.0, 3300.0)
LOSSES = sorted({63 * k for k in range(1, 51)} | {3072})
HALF = 63
LIST = 1000


class Refused(Exception):
    pass


class Recording:
    """files: (path, first sample, samples), int32 I and Q."""

    def __init__(self, path):
        self.utc0, self.gaps, self.offset = None, [], 0.0
        self.raw = os.path.isfile(path)
        try:
            if self.raw:
                with open(path + ".json") as f:
                    m = json.load(f)
                if m.get("rate") != RATE:
                    raise Refused("the recording must be at 48000 samples per second")
                self.files = [(path, 0, os.path.getsize(path) // 8)]
                self.mirrored = True
                self.offset = m.get("tx_freq", 0) - m.get("freq_hz", 0)
                self.key = m.get("key_start_sample"), m.get("key_end_sample")
            else:
                found = []
                for name in glob.glob(os.path.join(glob.escape(path), "*.cs24_32.json")):
                    with open(name) as f:
                        found.append((json.load(f), name[:-5]))
                if not found:
                    raise Refused("no .cs24_32 files with sidecars there")
                found.sort(key=lambda x: x[0]["first_sample"])
                if len({re.sub(r"-\d+\.cs24_32$", "", p) for _, p in found}) != 1:
                    raise Refused("the folder holds more than one run")
                m = found[0][0]
                if m["rate"] != RATE:
                    raise Refused("the recording must be at 48000 samples per second")
                self.mirrored, self.offset, self.key = m["mirrored"], m["audio_offset_hz"] or 0.0, None
                self.utc0 = datetime.datetime.fromisoformat(m["start_utc"])
                self.files, at = [], 0
                for s, p in found:
                    if s["first_sample"] != at or os.path.getsize(p) != 8 * s["samples"]:
                        raise Refused(f"{os.path.basename(p)}: a file is missing before it, or its length is wrong")
                    self.files.append((p, at, s["samples"]))
                    at += s["samples"]
                    self.gaps += [{"sample": g["sample"], "samples": g["length"], "cause": g["cause"]} for g in s["gaps"]]
        except (OSError, ValueError, KeyError) as e:
            raise Refused(f"cannot read the recording: {e!r}") from e
        self.samples = self.files[-1][1] + self.files[-1][2]

    def ints(self, a, b):
        """(n, 2) int32 of the samples a to b."""
        out = [np.empty((0, 2), "<i4")]
        for path, first, n in self.files:
            lo, hi = max(a, first), min(b, first + n)
            if lo < hi:
                out.append(np.fromfile(path, "<i4", 2 * (hi - lo), offset=8 * (lo - first)).reshape(-1, 2))
        return np.concatenate(out)

    def read(self, a, b):
        x = self.ints(a, b)
        z = np.empty(len(x), complex)
        z.real, z.imag = x[:, 0] / FULL, x[:, 1] / (-FULL if self.mirrored else FULL)
        return z

    def utc(self, seconds):
        if self.utc0 is None:
            return None
        return (self.utc0 + datetime.timedelta(seconds=seconds)).isoformat(timespec="milliseconds")


def db(power):
    return 10 * np.log10(np.asarray(power) + 1e-20)


def round_(x, n=2):
    return round(float(x), n)


def wrap(x):
    return (x + np.pi) % (2 * np.pi) - np.pi


def runs(mask):
    """[(first, end)] of the runs of True."""
    edges = np.flatnonzero(np.diff(np.concatenate([[False], mask, [False]]).astype(np.int8)))
    return list(zip(edges[::2].tolist(), edges[1::2].tolist()))


def levels(rec):
    """(power of each ms, clipped samples, peak of I or Q)"""
    power = np.zeros(rec.samples // MS, np.float32)
    clipped, peak = 0, 0
    for a in range(0, rec.samples, CHUNK):
        x = rec.ints(a, min(a + CHUNK, rec.samples))
        clipped += int(((x >= FULL - 1) | (x <= -FULL)).any(axis=1).sum())
        peak = max(peak, int(np.abs(x.astype(np.int64)).max(initial=0)))
        n = len(x) // MS
        power[a // MS:a // MS + n] = ((x[:n * MS].astype(float) / FULL) ** 2).sum(axis=1).reshape(-1, MS).mean(axis=1)
    return power, clipped, peak / FULL


def on_air(rec, level, expected):
    """(first ms, end ms) of the tone, from the first 100 ms in which it is within 20 dB of its loud parts to the last.
    It is looked for at its own frequency: the noise of the whole band can be less than 20 dB below it."""
    n = len(level) // 100
    if not n:
        raise Refused("the recording is shorter than 0.1 s")
    seconds = level[:n // 10 * 1000].reshape(-1, 1000) if n >= 10 else level[None, :n * 100]
    loudest = int(np.argmax(np.median(seconds, axis=1))) * 1000
    f0, _ = peak_hz(rec.read(loudest * MS, min(rec.samples, (loudest + 1000) * MS)), expected)
    p = np.abs(phasors(rec, 0, n * 10, f0)) ** 2
    blocks = db(p.reshape(n, 10).mean(axis=1))
    on = np.flatnonzero(blocks > np.percentile(blocks, 99) - DIP_DB_ON)
    loud = np.median(db(p.reshape(n, 10)[on].ravel()))

    def within(a, b):
        return a + np.flatnonzero(level[a:b] > loud - 10)
    lo = within(max(0, (on[0] - 1) * 100), (on[0] + 1) * 100)
    hi = within(on[-1] * 100, min(len(level), (on[-1] + 2) * 100))
    return int(lo[0]) if len(lo) else int(on[0] * 100), int(hi[-1]) + 1 if len(hi) else int((on[-1] + 1) * 100)


def peak_hz(z, near):
    """(Hz, power of the bin) of the strongest line within NEAR of the given frequencies."""
    w = np.hanning(len(z))
    s = np.abs(np.fft.fft(z * w, 4 * len(z)))
    f = np.fft.fftfreq(4 * len(z), 1 / RATE)
    index = np.flatnonzero(np.min([np.abs(f - n) for n in near], axis=0) <= NEAR)
    k = int(index[np.argmax(s[index])])
    a, b, c = np.log(s[[k - 1, k, (k + 1) % len(s)]] + 1e-30)
    delta = 0.5 * (a - c) / (a - 2 * b + c) if a - 2 * b + c else 0.0
    return float(f[k] + delta * RATE / len(s)), float(s[k])


def phasors(rec, start, count, f0):
    p = np.zeros(count, complex)
    for i in range(0, count, CHUNK // WINDOW):
        n = min(CHUNK // WINDOW, count - i)
        a = start + i * WINDOW
        z = rec.read(a, a + n * WINDOW)
        z *= np.exp(-2j * np.pi * f0 / RATE * np.arange(a, a + len(z)))
        p[i:i + n] = z.reshape(n, WINDOW).mean(axis=1)
    return p


def phase_steps(p, dipped):
    """(residual advance per window, its values, steps). A step is (window of its time, rad, first and last window)."""
    good = (np.abs(p) > 0.5 * np.median(np.abs(p))) & ~dipped
    g = np.flatnonzero(good)
    if len(g) < 10:
        raise Refused("too little of the tone to follow its phase")
    pair = np.flatnonzero(good[1:] & good[:-1])
    advance = np.angle(p[pair + 1] * np.conj(p[pair]))
    # The usual advance, over 2 s at a time: it follows a slow drift and is not moved by steps.
    at, value = [], []
    for block in range(0, len(p), 200):
        a, b = np.searchsorted(pair, [block, block + 200])
        if b - a >= 20:
            at.append(float(np.mean(pair[a:b])))
            value.append(float(np.median(advance[a:b])))
    if not at:
        at, value = [0.0], [float(np.median(advance))]
    base = np.interp(np.arange(len(p)), at, value)
    r = np.angle(p) - np.concatenate([[0], np.cumsum((base[1:] + base[:-1]) / 2)])
    r = wrap(r)
    delta = wrap(np.diff(r[g]))
    marked = np.flatnonzero((np.abs(delta) > STEP_RAD / 2) | ((np.diff(g) > 1) & (np.abs(delta) > 0.05)))
    groups = []
    for i in marked.tolist():
        if groups and i - groups[-1][1] <= 2:
            groups[-1][1] = i
        else:
            groups.append([i, i])
    steps = []
    for n, (i0, i1) in enumerate(groups):
        low = groups[n - 1][1] + 1 if n else 0
        high = groups[n + 1][0] + 1 if n + 1 < len(groups) else len(g)
        # The windows next to the step can hold some of each side: leave them out if there are enough others.
        before = g[max(low, i0 - SPAN):i0]
        before = before if len(before) >= 3 else g[low:i0 + 1][-SPAN:]
        after = g[i1 + 2:min(high, i1 + 2 + SPAN)]
        after = after if len(after) >= 3 else g[i1 + 1:high][:SPAN]
        if not len(before) or not len(after):
            continue
        size = float(wrap(np.angle(np.exp(1j * r[after]).mean()) - np.angle(np.exp(1j * r[before]).mean())))
        if abs(size) > STEP_RAD:
            worst = i0 + int(np.argmax(np.abs(delta[i0:i1 + 1])))
            steps.append((int(g[worst]) + 1, size, int(g[i0]), int(g[i1 + 1])))
    return base, steps


def fits(step, f):
    """Which losses would give this step, best first. A step is known only to a whole cycle."""
    found = sorted((abs(float(wrap(step - 2 * np.pi * f * n / RATE))), n) for n in LOSSES)
    return [{"samples": n, "residual_rad": round_(r, 3)} for r, n in found[:3]]


def spectrum(z, f):
    """(tone power, noise power in 3000 Hz of the passband on the tone's side, frequency) of one piece."""
    w = np.hanning(len(z))
    power = np.abs(np.fft.fft(z * w)) ** 2 / (len(z) * np.dot(w, w))
    freq = np.fft.fftfreq(len(z), 1 / RATE)
    side = 1 if f >= 0 else -1
    close = np.flatnonzero(np.abs(freq - f) <= NEAR)
    here = freq[close[np.argmax(power[close])]]
    near = np.abs(freq - here) <= NEAR
    band = (freq * side >= BAND[0]) & (freq * side <= BAND[1]) & ~near
    noise = power[band].mean()                                  # per bin
    return max(float(power[near].sum() - noise * near.sum()), 0.0), float(noise * 3000 * len(z) / RATE), float(here)


def analyze(rec, tone):
    power, clipped, peak = levels(rec)
    level = db(power)
    expected = [rec.offset + tone, rec.offset - tone]
    first, end = on_air(rec, level, expected)
    edge = int(EDGE_S * 1000)
    a, b = first + edge, end - edge
    if b - a < 1000:
        raise Refused(f"only {max(0, end - first) / 1000} s of signal; at least 1.2 s are needed")
    median = float(np.median(level[a:b]))
    low = level < median - DIP_DB
    dips = [(a + i, a + j) for i, j in runs(low[a:b])]

    # A second without a dip, from the middle on, to find the tone.
    at = next((t for t in [*range((a + b) // 2, b - 999, 1000), *range(a, b - 999, 1000)] if not low[t:t + 1000].any()), a)
    f0, _ = peak_hz(rec.read(at * MS, (at + 1000) * MS), expected)

    count = (b - a) // 10
    p = phasors(rec, a * MS, count, f0)
    base, found = phase_steps(p, low[a:a + count * 10].reshape(count, 10).any(axis=1))
    hz = f0 + base / (2 * np.pi * 0.01)
    measured = float(np.median(hz))

    steps = []
    for window, size, w0, w1 in found:
        t = a / 1000 + window * 0.01
        inside = any(i < a + (w1 + 1) * 10 and j > a + w0 * 10 for i, j in dips)
        steps.append({"time_s": round_(t, 3), "utc": rec.utc(t), "step_rad": round_(size, 3), "inside_dip": inside,
                      "fits": fits(size, float(hz[window]))})

    bad = np.zeros(len(level), bool)
    bad |= low
    for window, *_ in found:
        bad[max(0, a + window * 10 - 10):a + window * 10 + 10] = True
    tones, noises = [], []
    for t in range(a, b - 999, 1000):
        if not bad[t:t + 1000].any():
            s, n, _ = spectrum(rec.read(t * MS, (t + 1000) * MS), measured)
            tones.append(s)
            noises.append(n)
    snr = noise_on = None
    if tones:
        noise_on = round_(db(np.mean(noises)))
        snr = round_(db(np.mean(tones)) - db(np.mean(noises)))

    off, weights = [], []
    for i, j in ((0, first - edge), (end + edge, len(level))):
        for t in range(i, j - 99, 1000):
            z = rec.read(t * MS, min(t + 1000, j) * MS)
            off.append(spectrum(z, measured)[1])
            weights.append(len(z))
    floor = [float(np.median(level[i:j])) for i, j in ((0, first - edge), (end + edge, len(level))) if j - i >= 100]

    report = {
        "seconds": round_(rec.samples / RATE, 3),
        "on_air": {"start_s": round_(first / 1000, 3), "end_s": round_(end / 1000, 3), "start_utc": rec.utc(first / 1000),
                   "end_utc": rec.utc(end / 1000), "analysed": f"{EDGE_S} s in from each end"},
        "tone_hz": round_(measured, 3), "tone_hz_range": [round_(hz.min(), 3), round_(hz.max(), 3)],
        "median_dbfs": round_(median), "clipped_samples": clipped, "peak_dbfs": round_(20 * np.log10(peak + 1e-20)),
        "snr_3khz_db": snr, "noise_3khz_dbfs": noise_on,
        "snr_method": f"tone power within {NEAR:.0f} Hz of the tone against the mean noise of {BAND[0]:.0f} to {BAND[1]:.0f} Hz "
                      f"on the tone's side, scaled to 3000 Hz. Left out of the noise: {NEAR:.0f} Hz each side of the tone. "
                      "Harmonics and spurs count as noise",
        "snr_seconds_used": len(tones),
        "key_off_noise_3khz_dbfs": round_(db(np.average(off, weights=weights))) if off else None,
        "key_off_seconds": round_(sum(weights) / RATE, 2),
        "sequence_gaps": [{"time_s": round_(g["sample"] / RATE, 3), **g} for g in rec.gaps[:LIST]],
        "dip_count": len(dips),
        "dip_note": f"the noise with the key off is less than {DIP_DB} dB below the signal: a mute may not show as a dip"
                    if floor and max(floor) > median - DIP_DB else None,
        "dips": [{"time_s": i / 1000, "utc": rec.utc(i / 1000), "length_ms": j - i,
                  "depth_db": round_(median - level[i:j].min())} for i, j in dips[:LIST]],
        "phase_step_count": len(steps), "phase_steps": steps[:LIST],
        "fit_note": "samples lost that would give the step, at the tone measured there; a step is known only to a whole cycle",
    }
    return report


# ---- with the tap's times ----

def tap_report(path, rec, dips):
    """Lasting increases of the delay of the radio's packets, and the calculated transmit buffer around each dip."""
    import rb_play
    import rb_tap
    ns, seq, starts = rb_tap.load(path)
    found = rb_tap.sessions(ns, seq, starts)
    if not found:
        raise Refused("no session in the tap's file")
    first, end = found[-1]
    keep, position = rb_tap.timeline(seq[first:end])
    ns = ns[first:end][keep]
    sample = position * 126
    if not sample[-1] < rec.samples <= sample[-1] + 2 * 126:
        raise Refused("the tap's file is not the one from which this recording was converted")
    delay = (ns - ns[0]) / 1e9 - sample / RATE
    second = sample // RATE
    edges = np.flatnonzero(np.diff(second, prepend=-1))
    least = np.minimum.reduceat(delay, edges)
    seconds = second[edges]
    # The computer's clock and the radio's part slowly: take the usual rate out. The median of the change from one
    # second to the next is not moved by the steps that are looked for.
    slope = float(np.median(np.diff(least) / np.diff(seconds))) if len(least) > 1 else 0.0
    least = least - slope * seconds
    flat = delay - slope * sample / RATE
    losses, last = [], 0
    for k in range(1, len(least) - 2):
        before = least[max(last, k - 5):k].min()
        jump = least[k:k + 5].min() - before
        if jump * RATE >= 0.75 * HALF:
            i, j = edges[k - 1], edges[k + 1] if k + 1 < len(edges) else len(flat)
            low = np.flatnonzero(flat[i:j] < before + jump / 2)
            at = min(i + (int(low[-1]) + 1 if len(low) else 0), len(flat) - 1)
            losses.append({"time_s": round_(sample[at] / RATE, 3), "utc": rec.utc(sample[at] / RATE),
                           "samples_measured": round(float(jump * RATE)), "samples": HALF * round(float(jump * RATE) / HALF)})
            last = k

    with open(path + ".tx", "rb") as f:
        data = f.read()
    keyed = np.array([n for n, _, kind, mox in rb_tap.RECORD_TX.iter_unpack(data[:len(data) - len(data) % rb_tap.RECORD_TX.size])
                      if kind == rb_tap.DATA and mox], np.int64)
    levels_ = []
    if len(keyed):
        up = max(int(np.searchsorted(ns, keyed[0], "right")) - 1, 0)
        for d in dips:
            n = d["time_s"] * RATE
            t0 = int(ns[min(int(np.searchsorted(sample, n)), len(ns) - 1)])
            values = {}
            for dt in range(-1000, 1001, 100):
                t = t0 + dt * 10**6
                i = int(np.searchsorted(ns, t, "right")) - 1
                sent = int(np.searchsorted(keyed, t, "right"))
                if i < up or not sent or t > keyed[-1]:
                    continue
                silent = sum(x["samples"] for x in losses if x["time_s"] * RATE <= sample[i])
                values[dt] = int(rb_play.PRETX + sent * 126 - (sample[i] - sample[up]) - silent)
            levels_.append({"dip_time_s": d["time_s"], "at_dip": values.get(0),
                            "min": min(values.values(), default=None), "max": max(values.values(), default=None)})
    return {"note": "losses from the arrival times of the radio's packets; the buffer level is CALCULATED from keyed packets "
                    "sent and packets received (samples, 1 s either side of the dip), not read from the radio",
            "delay_drift_ppm": round_(slope * 1e6, 1), "lost_without_gap_count": len(losses), "lost_without_gap": losses[:LIST],
            "buffer_at_dips": levels_}


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    a.add_argument("recording", help="folder of rb_tap.py convert, or raw file of rb_tx_load.py")
    a.add_argument("--tone", type=float, default=1233.0, help="Hz (default 1233)")
    a.add_argument("--tap", help="the FILE of rb_tap.py")
    args = a.parse_args(argv)
    try:
        rec = Recording(args.recording)
        if args.tap and rec.raw:
            raise Refused("--tap goes with a folder of rb_tap.py convert")
        report = analyze(rec, args.tone)
        if args.tap:
            report["tap"] = tap_report(args.tap, rec, report["dips"])
    except (Refused, OSError) as e:
        print(f"tone_check: {e}", file=sys.stderr)
        return 2
    print(json.dumps(report, indent=1))
    return 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    sys.exit(main())
