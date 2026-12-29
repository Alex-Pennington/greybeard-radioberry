#!/usr/bin/env python3
"""Check one copied hour folder and join its audio. Reads the copy only; writes into OUT.
usage: python3 -I prep_hour.py HOURDIR OUT
Writes OUT/MODE.json (copy of hour.json), OUT/MODE.bin (copy), OUT/audio.wav (joined), OUT/prep.json (facts)."""
import hashlib, json, shutil, sys, wave
from pathlib import Path

def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()

hd, out = Path(sys.argv[1]), Path(sys.argv[2])
out.mkdir(parents=True, exist_ok=False)
hour = json.loads((hd / 'hour.json').read_text())
mode = hour['mode']
r = dict(folder=hd.name, mode=mode, problems=[])
# MANIFEST.sha256: every file listed
man = {}
for line in (hd / 'MANIFEST.sha256').read_text().splitlines():
    v, n = line.split(None, 1); man[n.strip().lstrip('*')] = v
r['manifest_files'] = len(man)
bad_man = [n for n, v in man.items() if not (hd / n).exists() or sha(hd / n) != v]
r['manifest_mismatch'] = bad_man
listed = set(man)
r['files_not_in_manifest'] = sorted(p.name for p in hd.iterdir() if p.is_file() and p.name not in listed and p.name != 'MANIFEST.sha256')
# payload against hour.json
pay = hd / hour['payload']
r['payload_sha256'] = sha(pay); r['payload_sha_ok'] = r['payload_sha256'] == hour['payload_sha256']
# sidecars
side = {}
for kind in ('cs24_32', 'wav'):
    rows = []
    for j in sorted(hd.glob(f'rx-*-[0-9][0-9][0-9][0-9][0-9].{kind}.json')):
        s = json.loads(j.read_text()); f = j.with_suffix('')
        got = sha(f)
        rows.append(dict(file=f.name, first_sample=s['first_sample'], samples=s['samples'], rate=s['rate'],
                         sha_ok=got == s['sha256'], gaps=s.get('gap_count', len(s.get('gaps', []))),
                         clipped=s.get('clipped_samples', s.get('audio_clipped_samples')), start_utc=s.get('start_utc'),
                         clock=s.get('clock')))
    side[kind] = rows
    for a, b in zip(rows, rows[1:]):
        if a['first_sample'] + a['samples'] != b['first_sample']:
            r['problems'].append(f'{kind} not contiguous at {b["file"]}')
    r['problems'] += [f'{x["file"]} SHA-256 differs from sidecar' for x in rows if not x['sha_ok']]
r['sidecars'] = side
r['parts'] = sorted(p.name for p in hd.glob('*.part'))
# join audio, frames copied unchanged
wavs = side['wav']
with wave.open(str(out / 'audio.wav'), 'wb') as w:
    w.setnchannels(1); w.setsampwidth(2); w.setframerate(48000)
    n = 0
    for x in wavs:
        with wave.open(str(hd / x['file']), 'rb') as rd:
            assert (rd.getnchannels(), rd.getsampwidth(), rd.getframerate()) == (1, 2, 48000), x['file']
            fr = rd.readframes(rd.getnframes())
            if rd.getnframes() != x['samples']:
                r['problems'].append(f'{x["file"]} header frames {rd.getnframes()} != sidecar {x["samples"]}')
            w.writeframes(fr); n += rd.getnframes()
r['audio_samples'] = n; r['audio_s'] = n / 48000
r['audio_sha256'] = sha(out / 'audio.wav')
shutil.copyfile(hd / 'hour.json', out / f'{mode}.json'); shutil.copyfile(pay, out / hour['payload'])
# recorder run report
runs = sorted(hd.glob('rx-*-run.json'))
if runs:
    rj = json.loads(runs[0].read_text())
    r['run'] = dict(file=runs[0].name, result=rj.get('result'), seconds=rj.get('seconds'), files=rj.get('files'),
                    gap_count=rj.get('gap_count'), gap_samples_known=rj.get('gap_samples_known'),
                    overloads=rj.get('source', {}).get('overloads'), resets=rj.get('source', {}).get('resets'),
                    events=rj.get('source', {}).get('events'), clipped_samples=rj.get('clipped_samples'),
                    audio_clipped_samples=rj.get('audio_clipped_samples'), drift_ppm=rj.get('clock', {}).get('drift_ppm'),
                    drift_s=rj.get('clock', {}).get('drift_s'), measured_over_s=rj.get('clock', {}).get('measured_over_s'),
                    synchronised=rj.get('clock', {}).get('synchronised'), clock_steps_s=rj.get('clock', {}).get('clock_steps_s'),
                    input_held_back_s=rj.get('input_held_back_s'), start_utc=rj.get('start_utc'))
else:
    r['run'] = None; r['problems'].append('no recorder -run.json')
r['runner_files'] = {n: (hd / n).exists() for n in ('sent.jsonl', 'hour.json', 'recorder.log', 'clock.json', 'not-counted.jsonl')}
(out / 'prep.json').write_text(json.dumps(r, indent=1))
print(json.dumps(dict(mode=mode, problems=r['problems'], manifest_mismatch=bad_man, payload_ok=r['payload_sha_ok'],
                      audio_s=r['audio_s'], run=r['run'] and {k: r['run'][k] for k in ('seconds','gap_count','overloads','clipped_samples','drift_ppm')})))
