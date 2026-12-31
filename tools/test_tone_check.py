#!/usr/bin/env python3
"""Tests for tone_check.py: made recordings with known faults. Disabled shows that the detector tests notice when a
detector is switched off."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rb_tap  # noqa: E402
import tone_check  # noqa: E402

A, HZ, FS = 0.25, 1233.0, 48000


def signal(seconds=12.0, hz=HZ, snr=40.0, drift=0.0, lost=(), mute=(), off=1.0, seed=1):
    """The receive stream: off s of noise, the tone, off s of noise. lost: (second, samples) taken out of the tone.
    mute: (second, seconds) set to zero. drift: Hz per second. snr: in 3000 Hz."""
    n = int(seconds * FS)
    t = (np.arange(n + sum(x for _, x in lost))) / FS
    z = A * np.exp(2j * np.pi * (hz * t + drift * t**2 / 2))
    for at, samples in sorted(lost, reverse=True):
        k = int(at * FS)
        z = np.delete(z, np.s_[k:k + samples])
    z = z[:n]
    for at, length in mute:
        z[int(at * FS):int((at + length) * FS)] = 0
    pad = np.zeros(int(off * FS))
    z = np.concatenate([pad, z, pad])
    rng = np.random.default_rng(seed)
    sigma = A * np.sqrt(FS / 3000 / 10**(snr / 10))
    return z + sigma / np.sqrt(2) * (rng.standard_normal(len(z)) + 1j * rng.standard_normal(len(z)))


def ints(z):
    """As the radio sends it: mirrored."""
    return np.rint(np.stack([z.real, -z.imag], 1) * 2**23).clip(-2**23, 2**23 - 1).astype("<i4")


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name

    def folder(self, z, size=None, gaps=(), name="f"):
        path = os.path.join(self.dir, name)
        os.makedirs(path)
        x, size = ints(z), size or len(z)
        for n, first in enumerate(range(0, len(x), size)):
            part = x[first:first + size]
            base = os.path.join(path, f"rx-1-{n:05d}.cs24_32")
            part.tofile(base)
            with open(base + ".json", "w") as f:
                json.dump({"first_sample": first, "samples": len(part), "rate": FS, "mirrored": True, "audio_offset_hz": 0,
                           "start_utc": "2027-01-01T00:00:00+00:00",
                           "gaps": [g for g in gaps if first <= g["sample"] < first + size]}, f)
        return path

    def check(self, *args, expect=0):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(tone_check.main(list(args)), expect, err.getvalue())
        return json.loads(out.getvalue()) if not expect else err.getvalue()


class Detect(Base):
    def test_a_clean_tone(self):
        r = self.check(self.folder(signal(snr=30.0)))
        self.assertAlmostEqual(r["snr_3khz_db"], 30, delta=1)
        self.assertAlmostEqual(r["tone_hz"], HZ, delta=0.02)
        self.assertAlmostEqual(r["median_dbfs"], 20 * np.log10(A), delta=0.2)
        self.assertAlmostEqual(r["on_air"]["start_s"], 1, delta=0.01)
        self.assertAlmostEqual(r["on_air"]["end_s"], 13, delta=0.01)
        self.assertEqual(r["on_air"]["start_utc"], "2027-01-01T00:00:01.000+00:00")
        self.assertEqual((r["dip_count"], r["phase_step_count"], r["clipped_samples"]), (0, 0, 0))
        self.assertAlmostEqual(r["key_off_noise_3khz_dbfs"], 20 * np.log10(A) - 30, delta=1)
        self.assertLess(r["peak_dbfs"], -9)

    def test_a_slow_drift_is_no_step(self):
        r = self.check(self.folder(signal(seconds=60, drift=0.02)))
        self.assertEqual((r["dip_count"], r["phase_step_count"]), (0, 0), r["phase_steps"])
        self.assertAlmostEqual(r["tone_hz_range"][1] - r["tone_hz_range"][0], 1.2, delta=0.2)
        self.assertGreater(r["snr_3khz_db"], 38)

    def lose(self, samples):
        for at in (5.0, 5.0037):                        # at a window's edge, and inside one
            with self.subTest(at=at):
                r = self.check(self.folder(signal(lost=[(at, samples)]), name=f"f{samples}-{at}"))
                self.assertEqual((r["phase_step_count"], r["dip_count"]), (1, 0), r["phase_steps"])
                step = r["phase_steps"][0]
                self.assertAlmostEqual(step["time_s"], at + 1, delta=0.02)
                want = float(tone_check.wrap(2 * np.pi * HZ * samples / FS))
                self.assertAlmostEqual(step["step_rad"], want, delta=0.05)
                self.assertEqual(step["fits"][0]["samples"], samples)
                self.assertLess(step["fits"][0]["residual_rad"], 0.05)
                self.assertFalse(step["inside_dip"])

    def test_63_samples_lost(self):
        self.lose(63)

    def test_3072_samples_lost(self):
        self.lose(3072)

    def test_a_mute_without_a_step(self):
        r = self.check(self.folder(signal(mute=[(5, 0.05)])))
        self.assertEqual((r["dip_count"], r["phase_step_count"]), (1, 0), r["phase_steps"])
        d = r["dips"][0]
        self.assertEqual((d["time_s"], d["length_ms"]), (6.0, 50))
        self.assertGreater(d["depth_db"], 20)
        self.assertGreater(r["snr_3khz_db"], 38)

    def test_a_mute_with_a_step(self):
        z = signal(mute=[(5, 0.05)])
        z[int(6.02 * FS):] *= np.exp(1j * 1.0)
        r = self.check(self.folder(z))
        self.assertEqual((r["dip_count"], r["phase_step_count"]), (1, 1), r["phase_steps"])
        self.assertAlmostEqual(r["phase_steps"][0]["step_rad"], 1.0, delta=0.05)
        self.assertTrue(r["phase_steps"][0]["inside_dip"])

    def test_a_sequence_gap(self):
        z = signal()
        z[6 * FS:6 * FS + 3 * 126] = 0                  # filled with zeros: the time is kept, so there is no step
        r = self.check(self.folder(z, gaps=[{"sample": 6 * FS, "length": 378, "cause": "packets lost"}]))
        self.assertEqual(r["sequence_gaps"], [{"time_s": 6.0, "sample": 6 * FS, "samples": 378, "cause": "packets lost"}])
        self.assertEqual((r["dip_count"], r["phase_step_count"]), (1, 0), r["phase_steps"])
        self.assertIn(r["dips"][0]["length_ms"], (7, 8))

    def test_several_files_and_clipping(self):
        z = signal()
        z[3 * FS] = 1.5
        r = self.check(self.folder(z, size=5 * FS))
        self.assertEqual((r["seconds"], r["clipped_samples"], r["phase_step_count"]), (14.0, 1, 0))

    def test_the_raw_file_of_rb_tx_load(self):
        path = os.path.join(self.dir, "raw")
        ints(signal(hz=-HZ)).tofile(path)
        with open(path + ".json", "w") as f:
            json.dump({"rate": FS, "tx_freq": 7_000_000, "freq_hz": 7_000_000, "key_start_sample": FS,
                       "key_end_sample": 13 * FS}, f)
        r = self.check(path)
        self.assertAlmostEqual(r["tone_hz"], -HZ, delta=0.02)
        self.assertAlmostEqual(r["snr_3khz_db"], 40, delta=1)
        self.assertIn("rb_tap", self.check(path, "--tap", path, expect=2))

    def test_what_cannot_be_read(self):
        self.check(self.dir, expect=2)
        self.check(self.folder(signal(seconds=0.3, off=0)), expect=2)


class Tap(Base):
    """A tap file whose arrival times show what the sequence numbers do not."""

    def make(self, seconds=30, ppm=100.0, lose=(), gap=(), mute=()):
        """lose: packet numbers at which 63 samples go missing before the host numbers the next packet."""
        n = seconds * FS // 126
        rng = np.random.default_rng(2)
        k = np.arange(n)
        t = k * 126 / FS * (1 + ppm * 1e-6) + rng.random(n) * 0.0005
        t[rng.random(n) < 0.001] += 0.03                                  # a busy computer now and then
        for at in lose:
            t[at:] += 63 / FS
        for at in gap:
            t[at:] += 126 / FS                                            # one packet lost: its number too
        seq = k + sum((k >= at).astype(int) for at in gap)
        ns = 10**18 + (t * 1e9).astype(np.int64)
        body = bytes(1024)
        with open(os.path.join(self.dir, "tap.bin"), "wb") as f:
            for s, when in zip(seq.tolist(), ns.tolist()):
                f.write(when.to_bytes(8, "little") + b"\xef\xfe\x01\x06" + s.to_bytes(4, "big") + body)
        with open(os.path.join(self.dir, "tap.bin.tx"), "wb") as f:
            for i, when in enumerate(ns[10:].tolist()):
                f.write(rb_tap.RECORD_TX.pack(when + 1000, i, rb_tap.DATA, 1))
        z = signal(seconds=(seq[-1] + 1) * 126 / FS - 2, mute=mute)
        z = z[:(seq[-1] + 1) * 126]
        return self.folder(z), os.path.join(self.dir, "tap.bin")

    def test_samples_lost_without_a_gap_are_listed_with_their_time(self):
        rec, tap = self.make(lose=[5000, 8000], gap=[2000])
        r = self.check(rec, "--tap", tap)["tap"]
        self.assertEqual(r["lost_without_gap_count"], 2, r["lost_without_gap"])
        for found, at in zip(r["lost_without_gap"], (5000, 8000)):
            self.assertEqual(found["samples"], 63)
            self.assertAlmostEqual(found["time_s"], (at + 1) * 126 / FS, delta=0.05)
        self.assertAlmostEqual(r["delay_drift_ppm"], 100, delta=20)

    def test_a_steady_clock_difference_lists_nothing(self):
        for ppm in (-150.0, 150.0):
            with self.subTest(ppm):
                rec, tap = self.make(ppm=ppm)
                self.assertEqual(self.check(rec, "--tap", tap)["tap"]["lost_without_gap_count"], 0)
                os.rename(rec, rec + str(ppm))

    def test_the_buffer_around_a_dip_is_said_to_be_calculated(self):
        rec, tap = self.make(mute=[(10, 0.05)])
        r = self.check(rec, "--tap", tap)["tap"]
        self.assertIn("CALCULATED", r["note"])
        b = r["buffer_at_dips"][0]
        # One keyed packet for each received one, and 960 samples to begin with.
        self.assertAlmostEqual(b["at_dip"], 960, delta=300)
        self.assertLessEqual(b["min"], b["at_dip"])
        self.assertGreaterEqual(b["max"], b["at_dip"])

    def test_another_tap_file_is_refused(self):
        rec, tap = self.make()
        with open(tap, "r+b") as f:
            f.truncate(5000 * rb_tap.RECORD)
        self.assertIn("not the one", self.check(rec, "--tap", tap, expect=2))


class Disabled(unittest.TestCase):
    """Each detector switched off: its tests must then fail."""

    def fails(self, case, name, patch):
        with patch:
            result = unittest.TestResult()
            case(name).run(result)
        self.assertFalse(result.wasSuccessful(), f"{name} passes with its detector off")
        self.assertEqual(result.errors, [], name)

    def test_phase_steps(self):
        for name in ("test_63_samples_lost", "test_3072_samples_lost", "test_a_mute_with_a_step"):
            self.fails(Detect, name, mock.patch.object(tone_check, "STEP_RAD", 4.0))

    def test_dips(self):
        for name in ("test_a_mute_without_a_step", "test_a_mute_with_a_step", "test_a_sequence_gap"):
            self.fails(Detect, name, mock.patch.object(tone_check, "DIP_DB", 500))

    def test_losses_from_the_delay(self):
        self.fails(Tap, "test_samples_lost_without_a_gap_are_listed_with_their_time", mock.patch.object(tone_check, "HALF", 100000))


if __name__ == "__main__":
    unittest.main()
