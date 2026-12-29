#!/usr/bin/env python3
"""Collect results into /scratch/hours21/report.json and report.md. Reads only work/ and incoming/."""
import json, re
from pathlib import Path
H = Path('/scratch/hours21')
ORDER = '75S 75L 150S 150L 300S 300L 600S 600L 1200S 1200L 2400S 2400L 4800S C3200US C3200VS C3200S C3200M C3200L C3200VL C4800US C4800VS'.split()
rows = []
for m in ORDER:
    w = H / 'work' / m; r = dict(mode=m)
    p = json.loads((w / 'prep.json').read_text()) if (w / 'prep.json').exists() else None
    r['prep'] = p and dict(problems=p['problems'], manifest_mismatch=p['manifest_mismatch'], payload_ok=p['payload_sha_ok'],
                           files_checked=sum(len(v) for v in p['sidecars'].values()), audio_s=round(p['audio_s'], 3),
                           audio_sha256=p['audio_sha256'], run=p['run'], folder=p['folder'],
                           sidecar_gaps=sum(x['gaps'] or 0 for v in p['sidecars'].values() for x in v),
                           runner_files=p['runner_files'])
    tries = []
    for t in (1, 2):
        if not (w / f'meta{t}.json').exists(): continue
        meta = json.loads((w / f'meta{t}.json').read_text())
        txt = (w / f'result{t}.txt').read_text().strip()
        verdict, _, js = txt.partition(' {'); res = json.loads('{' + js) if js else {}
        log = {}
        for lf in list((w / f'rx{t}').glob('*/modem.log')) + list((w / f'rx{t}').glob('*/*.log')):
            s = lf.read_text(errors='replace')
            for k, pat in (('foff_hz', r'foff=([+-]?[\d.]+) Hz'), ('level_over_noise_db', r'level ([\d.]+) dB over the noise'),
                           ('quality_db', r'quality ([\d.]+) dB'), ('sync_s', r'preamble sync at ([\d.]+) s'),
                           ('burst', r'burst 1 \(([\d.]+-[\d.]+) s of input\)')):
                mm = re.search(pat, s)
                if mm: log[k] = mm.group(1)
            log['log'] = str(lf.relative_to(H))
        tries.append(dict(try_=t, verdict=verdict.strip(), rc=meta['rc'], start=meta['start'], end=meta['end'], **res, rxlog=log))
    r['tries'] = tries
    rl = H / 'incoming' / (r['prep'] or {}).get('folder', 'x') / 'recorder.log'
    if rl.exists():
        last = [l for l in rl.read_text().splitlines() if 'drift' in l and l.startswith('rx_record: ') and 'ppm' in l and not l.startswith('rx_record: {')]
        r['recorder_log_last_drift_line'] = last[-1] if last else None
    rows.append(r)
(H / 'report.json').write_text(json.dumps(rows, indent=1))
def g(d, k, dflt='not known'):
    v = d.get(k) if d else None
    return dflt if v is None else v
out = ['| Mode | Found | Bursts | EOM | Bits rx | Wrong | Missing | Extra | Slip | Result | Rx MiB | Rx CPU s | Wall s | Rec s | Gaps | Overloads | Clipped I/Q | Clipped audio | Drift ppm (end) | foff Hz | Level over noise dB | Quality dB |',
       '|' + '---|' * 22]
npass = 0
for r in rows:
    t = r['tries'][0] if r['tries'] else {}
    run = (r['prep'] or {}).get('run') or {}
    ok = bool(t) and t['rc'] == 0; npass += ok
    res = ('PASS' if ok else 'FAIL') + ('' if len(r['tries']) < 2 else f" (try 2: {'PASS' if r['tries'][1]['rc']==0 else 'FAIL'})")
    lg = t.get('rxlog', {})
    out.append('| ' + ' | '.join(str(x) for x in [r['mode'], g(t,'found'), g(t,'bursts'), g(t,'eom'), g(t,'bits_received'), g(t,'wrong'), g(t,'missing'), g(t,'extra'),
        g(t,'slip','none'), res, g(t,'receiver_mib'), g(t,'receiver_cpu_s'), g(t,'wall_s'), g(run,'seconds'), g(run,'gap_count'), g(run,'overloads'),
        g(run,'clipped_samples'), g(run,'audio_clipped_samples'), g(run,'drift_ppm'), lg.get('foff_hz','not known'), lg.get('level_over_noise_db','not known'), lg.get('quality_db','not known')]) + ' |')
out.append(f'\nPassed {npass} of {len(rows)}; failed {len(rows)-npass}.')
(H / 'report.md').write_text('\n'.join(out) + '\n')
print('\n'.join(out))
