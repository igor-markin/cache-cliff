"""Chars per token by script, from local transcripts: consecutive main-conversation calls with exactly one
text tool_result between them and nothing else; delta = ctx(next) - ctx(prev) - output(prev). Linear fit
delta = a + chars / r per script, on results of 2,000+ characters."""
import json, glob, os, re, statistics, collections
CYR = re.compile('[Ѐ-ӿ]'); HEB = re.compile('[֐-׿]'); LAT = re.compile('[A-Za-z]')
def ctx(u): return (u.get('input_tokens') or 0) + (u.get('cache_read_input_tokens') or 0) + (u.get('cache_creation_input_tokens') or 0)
def script(t):
    c, h, l = len(CYR.findall(t)), len(HEB.findall(t)), len(LAT.findall(t)); n = c + h + l
    if n < 0.5 * len(t): return None
    for name, k in (('ru', c), ('he', h), ('en', l)):
        if k >= 0.85 * n: return name
    return None
pts = collections.defaultdict(list)
for f in glob.glob(os.path.expanduser('~/.claude/projects/*/*.jsonl')):
    rows = []
    for line in open(f, encoding='utf-8', errors='ignore'):
        try: d = json.loads(line)
        except ValueError: continue
        if d.get('isSidechain'): continue
        rows.append(d)
    # collapse streamed assistant parts: keep last usage per message id, at position of last part
    last_call, between, seen = None, [], {}
    for d in rows:
        t = d.get('type'); m = d.get('message') if isinstance(d.get('message'), dict) else {}
        if t == 'assistant' and m.get('usage'):
            if last_call and last_call[0] == m.get('id'):
                last_call = (m.get('id'), m['usage']); continue
            if last_call and len(between) == 1 and between[0] is not None:
                text = between[0]; s = script(text)
                if s and len(text) >= 2000:
                    delta = ctx(m['usage']) - ctx(last_call[1]) - (last_call[1].get('output_tokens') or 0)
                    if delta > 0: pts[s].append((len(text), delta))
            last_call, between = (m.get('id'), m['usage']), []
        elif t == 'user':
            c = m.get('content')
            if isinstance(c, list):
                for b in c:
                    if isinstance(b, dict) and b.get('type') == 'tool_result':
                        x = b.get('content')
                        if isinstance(x, list):
                            if any(isinstance(y, dict) and y.get('type') != 'text' for y in x): between.append(None); continue
                            x = ''.join(y.get('text', '') for y in x if isinstance(y, dict))
                        between.append(x if isinstance(x, str) else None)
                    else: between.append(None)
            else: between.append(None)
        elif t == 'attachment':
            k = (d.get('attachment') or {}).get('type')
            if k in ('hook_additional_context', 'deferred_tools_delta', 'mcp_instructions_delta', 'hook_success'):
                if k != 'hook_success': between.append(None)
        elif t == 'system' and d.get('subtype') == 'compact_boundary':
            between.append(None)
def fit(p):
    xs = [a for a, _ in p]; ys = [b for _, b in p]; mx, my = statistics.mean(xs), statistics.mean(ys)
    sxx = sum((x - mx) ** 2 for x in xs); b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    return my - b * mx, 1 / b
for s, p in pts.items():
    ratios = sorted(a / b for a, b in p)
    a, r = fit(p) if len(p) > 2 else (0, 0)
    print(f'{s}: n={len(p)} median chars/token={statistics.median(ratios):.2f} p25={ratios[len(ratios)//4]:.2f} p75={ratios[3*len(ratios)//4]:.2f} fit: {r:.2f} chars/token, intercept {a:.0f} tokens')
