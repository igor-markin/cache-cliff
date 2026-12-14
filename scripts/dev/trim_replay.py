#!/usr/bin/env python3
"""Offline replay of Bash output trimming over Claude Code transcripts (dev tool, reads transcripts only).

  python3 -I trim_replay.py --projects ~/.claude/projects --cc-path scripts --out OUT.json

For every main-chain Bash result it runs cache_cliff.trim_output (the shipped code, with a temporary output_dir)
and the 0.2.9 rule (head + tail of long_output_chars / 2 above big_tool_output_chars, no skip list).
Cost weight of a result = tokens * (5-minute write + cache read * later main-chain calls in the same segment,
up to the next compact_boundary), tokens = characters / chars_per_token, list prices of the segment's model.
Quality proxy: lines matching trim_signal_pattern in the original and the share still visible.
"""
import argparse, bisect, collections, glob, json, os, re, sys, tempfile


def text_of(c):
    if isinstance(c, str): return c
    if isinstance(c, list): return '\n'.join(b.get('text', '') for b in c if isinstance(b, dict) and b.get('type') == 'text')
    return ''


def segments(path):
    seg, seen = [], set()
    with open(path, encoding='utf-8', errors='replace') as f:
        for raw in f:
            try: d = json.loads(raw)
            except ValueError: continue
            if d.get('type') == 'system' and d.get('subtype') == 'compact_boundary':
                if seg: yield seg
                seg = []; continue
            if d.get('isSidechain'): continue
            u = d.get('uuid')
            if u in seen: continue
            if u: seen.add(u)
            seg.append(d)
    if seg: yield seg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--projects', default=os.path.expanduser('~/.claude/projects'))
    ap.add_argument('--cc-path', required=True)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    sys.path.insert(0, a.cc_path)
    import cache_cliff as cc
    S = dict(cc.DEFAULTS, output_dir=tempfile.mkdtemp())
    rx = re.compile(S['trim_signal_pattern'], re.I)
    keep, old_min, cpt = S['long_output_chars'] // 2, S['big_tool_output_chars'], S['chars_per_token']
    files = [p for p in glob.glob(os.path.join(a.projects, '**', '*.jsonl'), recursive=True) if '/subagents/' not in p]
    U, C = collections.Counter(), collections.Counter()
    for p in files:
        for seg in segments(p):
            uses, calls, mids, model = {}, [], set(), None
            for i, d in enumerate(seg):
                m = d.get('message') or {}
                if d.get('type') != 'assistant': continue
                if m.get('id') and m['id'] not in mids and m.get('usage'):
                    mids.add(m['id']); calls.append(i); model = model or m.get('model')
                for b in m.get('content') or []:
                    if isinstance(b, dict) and b.get('type') == 'tool_use': uses[b.get('id')] = b
            if not calls: continue
            r = cc.rates(model or S['default_model'], S)
            for i, d in enumerate(seg):
                cont = (d.get('message') or {}).get('content') if d.get('type') == 'user' else None
                for b in cont if isinstance(cont, list) else []:
                    if not isinstance(b, dict) or b.get('type') != 'tool_result': continue
                    u = uses.get(b.get('tool_use_id')) or {}
                    if u.get('name') != 'Bash': continue
                    t = text_of(b.get('content'))
                    if len(t) <= 1000: continue
                    steps = len(calls) - bisect.bisect_right(calls, i)
                    usd = lambda n: n / cpt * (r[1] + steps * r[3]) / 1e6
                    sig = {ln.strip() for ln in t.split('\n') if ln.strip() and rx.search(ln)}
                    ev = {'tool_name': 'Bash', 'tool_input': u.get('input') or {}, 'tool_response': {'stdout': t, 'stderr': ''}}
                    new = cc.trim_output(ev, {}, S, 'replay')
                    if len(t) > S['trim_min_chars'] and new is None and len(t) > 2 * keep: C['skipped_read_cmd'] += 1; U['skipped_read_cmd'] += usd(len(t))
                    old = t if len(t) <= old_min or len(t) <= 2 * keep else t[:keep] + 'M' * 200 + t[-keep:]
                    for name, shown in (('old', old), ('new', new['stdout'] if new else t)):
                        if len(shown) < len(t):
                            C[name + '_cut'] += 1; U[name + '_saved'] += usd(len(t) - len(shown))
                            C[name + '_sig_total'] += len(sig); C[name + '_sig_kept'] += sum(1 for x in sig if x in shown)
    res = dict(files=len(files), usd={k: round(v, 2) for k, v in U.items()}, counts=dict(C))
    for n in ('old', 'new'):
        if C[n + '_sig_total']: res[n + '_sig_kept_pct'] = round(100 * C[n + '_sig_kept'] / C[n + '_sig_total'], 1)
    json.dump(res, open(a.out, 'w'), indent=1)
    print(json.dumps(res))


if __name__ == '__main__':
    main()
