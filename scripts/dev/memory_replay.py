#!/usr/bin/env python3
"""Offline measurement for the SQLite memory ideas over Claude Code transcripts (dev tool, reads transcripts only).

  python3 -I memory_replay.py --projects ~/.claude/projects --cc-path scripts --out OUT.json

1. repeats: a main-chain tool result whose text equals an earlier result in the same segment (up to the next
   compact_boundary, so the earlier copy is still in context). Saving if it were replaced by a ~100-character
   "same as output #N" line. Split by tool and by size.
2. trimmed reads: how often the model goes back to a file cache-cliff saved (path contains /cache-cliff/out/),
   i.e. how much a search over saved outputs (FTS5) could be used.
3. after compact: in the first 40 main-chain tool calls after a compact_boundary, Read/cat of a file that was
   read or edited before it in the same session (re-discovery a state block could spare), with its weight.
Cost weight of a result = tokens * (5-minute write + cache read * later main-chain calls in the segment),
tokens = characters / chars_per_token, list prices of the segment's model (same as trim_replay.py).
"""
import argparse, bisect, collections, glob, hashlib, json, os, re, sys

MARK = 100
OUT_DIR = re.compile(r'cache-cliff/out/')
READ_CMD = re.compile(r'(?:^|[;&|]\s*)(?:cat|sed\s+-n\s+\S+|head(?:\s+-n?\s*\d+)?|tail(?:\s+-n?\s*\d+)?)\s+([^\s|;&>]+)')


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
                yield seg; seg = []; continue
            if d.get('isSidechain'): continue
            u = d.get('uuid')
            if u in seen: continue
            if u: seen.add(u)
            seg.append(d)
    yield seg


def size_bucket(n):
    for b in (200, 1000, 4000, 10000):
        if n <= b: return '<=%d' % b
    return '>10000'


def tool_files(u):
    """Files a tool call reads or edits: (path, 'read'|'edit')."""
    n, i = u.get('name'), u.get('input') or {}
    if n in ('Read', 'NotebookRead') and i.get('file_path'): return [(i['file_path'], 'read')]
    if n in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit') and (i.get('file_path') or i.get('notebook_path')):
        return [(i.get('file_path') or i.get('notebook_path'), 'edit')]
    if n == 'Bash': return [(m.group(1), 'read') for m in READ_CMD.finditer(i.get('command') or '')]
    return []


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--projects', default=os.path.expanduser('~/.claude/projects'))
    ap.add_argument('--cc-path', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--min', type=int, default=200, help='smallest result counted as a repeat')
    a = ap.parse_args()
    sys.path.insert(0, a.cc_path)
    import cache_cliff as cc
    S = dict(cc.DEFAULTS)
    cpt = S['chars_per_token']
    files = [p for p in glob.glob(os.path.join(a.projects, '**', '*.jsonl'), recursive=True) if '/subagents/' not in p]
    U, C = collections.Counter(), collections.Counter()
    all_usd = 0.0
    for p in files:
        known = set()      # files touched earlier in the session (all segments)
        for k, seg in enumerate(segments(p)):
            uses, calls, mids, model, order = {}, [], set(), None, []
            for i, d in enumerate(seg):
                m = d.get('message') or {}
                if d.get('type') != 'assistant': continue
                if m.get('id') and m['id'] not in mids and m.get('usage'):
                    mids.add(m['id']); calls.append(i); model = model or m.get('model')
                    c = cc.call_cost(m.get('model') or S['default_model'], m['usage'], S)
                    if c: all_usd += c
                for b in m.get('content') or []:
                    if isinstance(b, dict) and b.get('type') == 'tool_use': uses[b.get('id')] = b; order.append(b.get('id'))
            if k > 0: C['compactions'] += 1
            if not calls:
                for tid in order: known.update(f for f, _ in tool_files(uses[tid]))
                continue
            r = cc.rates(model or S['default_model'], S)
            seen, nth, early = {}, 0, set(order[:40]) if k > 0 else set()
            before = set(known)
            for i, d in enumerate(seg):
                cont = (d.get('message') or {}).get('content') if d.get('type') == 'user' else None
                for b in cont if isinstance(cont, list) else []:
                    if not isinstance(b, dict) or b.get('type') != 'tool_result': continue
                    u = uses.get(b.get('tool_use_id')) or {}
                    name = u.get('name') or '?'
                    tool = 'MCP' if name.startswith('mcp__') else name
                    t = text_of(b.get('content'))
                    steps = len(calls) - bisect.bisect_right(calls, i)
                    usd = lambda n: n / cpt * (r[1] + steps * r[3]) / 1e6
                    nth += 1
                    cmd = (u.get('input') or {}).get('command') or json.dumps(u.get('input') or {})
                    if OUT_DIR.search(cmd) or OUT_DIR.search(json.dumps(u.get('input') or {})):
                        C['saved_output_reads'] += 1; U['saved_output_reads'] += usd(len(t))
                    if b.get('tool_use_id') in early:
                        hit = [f for f, kind in tool_files(u) if kind == 'read' and f in before]
                        if hit: C['post_compact_reread'] += 1; U['post_compact_reread'] += usd(len(t))
                    for f, _ in tool_files(u): known.add(f)
                    if len(t) < a.min: continue
                    h = hashlib.sha1(t.encode('utf-8', 'replace')).hexdigest()
                    if h in seen:
                        key = '%s %s' % (tool, size_bucket(len(t)))
                        C['rep ' + key] += 1; U['rep ' + key] += usd(max(0, len(t) - MARK))
                        C['rep_total'] += 1; U['rep_total'] += usd(max(0, len(t) - MARK))
                        if name == 'Bash':
                            C['rep_bash'] += 1; U['rep_bash'] += usd(max(0, len(t) - MARK))
                            if seen[h][1] == cmd: C['rep_bash_same_cmd'] += 1; U['rep_bash_same_cmd'] += usd(max(0, len(t) - MARK))
                    else: seen[h] = (nth, cmd)
                    C['results_counted'] += 1; U['results_counted'] += usd(len(t))
    res = dict(files=len(files), all_calls_usd=round(all_usd, 2),
               usd={k: round(v, 2) for k, v in sorted(U.items())}, counts=dict(sorted(C.items())))
    json.dump(res, open(a.out, 'w'), indent=1, ensure_ascii=False)
    print(json.dumps(res, ensure_ascii=False))


if __name__ == '__main__':
    main()
