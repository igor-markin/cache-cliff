"""How good is the no-transcript estimate? Replays local transcripts: at each user prompt compares the plugin's
estimate C_est = S + chars / chars_per_token + image_tokens (characters counted as the hooks count them) with the
real context C from usage, and the hint decision both ways."""
import sys, os, json, glob, statistics, collections
sys.path.insert(0, os.path.expanduser('~/cache-cliff/scripts'))
import cache_cliff as cc
s = cc.load_settings(env={})
CPT = float(sys.argv[1]) if len(sys.argv) > 1 else 2.2
def sessions():
    for f in glob.glob(os.path.expanduser('~/.claude/projects/*/*.jsonl')):
        yield f
rows = []; S_all = []; miss_all = []
for f in sessions():
    chars = img = 0; calls = []; seen = {}; last = None
    for line in open(f, encoding='utf-8', errors='ignore'):
        try: d = json.loads(line)
        except ValueError: continue
        if d.get('isSidechain'): continue
        if d.get('type') == 'system' and d.get('subtype') == 'compact_boundary':
            chars = img = 0; calls = []; seen = {}; continue
        m = d.get('message') if isinstance(d.get('message'), dict) else {}
        t = d.get('type'); at = cc._ts(d.get('timestamp'))
        c = m.get('content')
        if t == 'user':
            prompt = isinstance(c, str) or (isinstance(c, list) and any(isinstance(b, dict) and b.get('type') == 'text' for b in c)
                                             and not any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in c))
            if prompt and not d.get('isMeta') and len(calls) >= s['miss_rate_min_calls'] and at:
                C, S, miss, ttl, model = cc.measure(calls, s)
                if model in cc.PRICES:
                    rows.append((f, C, S, chars, img, miss, ttl, model, (at - (last or at)) / 60))
            x = cc.measure_size(c, s); chars += x[0]; img += x[1]
        elif t == 'assistant' and m.get('usage'):
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get('type') == 'text': chars += len(b.get('text', ''))
                    elif isinstance(b, dict) and b.get('type') == 'tool_use': chars += cc.measure_size(b.get('input'), s)[0]
            k = m.get('id') or d.get('uuid')
            if k in seen: calls[seen[k]] = (at, (m.get('model') or '').split('[')[0], m['usage'])
            elif at: seen[k] = len(calls); calls.append((at, (m.get('model') or '').split('[')[0], m['usage']))
        if at: last = at
import hashlib
half = lambda f: int(hashlib.sha256(f.encode()).hexdigest(), 16) % 2
train = [r for r in rows if half(r[0]) == 0]; test = [r for r in rows if half(r[0]) == 1]
S_med = statistics.median(r[2] for r in train); miss_med = statistics.median(r[5] for r in train)
K = statistics.median(r[1] / (S_med + r[3] / CPT + r[4]) for r in train)
def evaluate(rs, k):
    errs = []; agree = fp = fn = 0
    for f, C, S, chars, img, miss, ttl, model, pause in rs:
        est = k * (S_med + chars / CPT + img); errs.append(est / C - 1)
        def hint(c, S_, m):
            stay, fresh = cc.costs(c, S_, s['handoff_tokens'], s['steps_ahead'], m, ttl, pause, cc.rates(model, s, c), cc.rates(model, s, S_ + s['handoff_tokens']), out=cc.out_rate(model, s, c))
            return c >= s['min_context_tokens'] and stay > fresh
        hr, he = hint(C, S, miss), hint(int(est), S_med, miss_med)
        if hr == he: agree += 1
        elif he: fp += 1
        else: fn += 1
    a = sorted(abs(e) for e in errs); n = len(rs)
    return f'n={n} |err| median {statistics.median(a):.1%} p90 {a[int(.9*n)]:.1%} signed {statistics.median(errs):+.1%}; agree {agree/n:.1%}, false hints {fp/n:.1%}, missed {fn/n:.1%}'
print(f'train sessions={len({r[0] for r in train})} test sessions={len({r[0] for r in test})} S_median={S_med:,.0f} miss_median={miss_med:.4f} chars_per_token={CPT} calibration K={K:.3f}')
print('test, uncalibrated:', evaluate(test, 1.0))
print('test, calibrated:  ', evaluate(test, K))
