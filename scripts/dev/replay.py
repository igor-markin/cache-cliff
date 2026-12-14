#!/usr/bin/env python3
"""Offline replay of cache-cliff hints over Claude Code transcripts (dev tool, reads transcripts only).

  python3 replay.py run --projects ~/.claude/projects --cc-path scripts --out OUT --mode ideal|remind
          [--no-dedup] [--unpriced skip|drop] [--prices FILE.json] [--handoff-ctx hint|end] [--tag NAME] [--tz ZONE]
  python3 replay.py summarize --projects ~/.claude/projects --cc-path scripts --out OUT [--top 5] [--tz ZONE]

Hints are decided as cache_cliff.decide() does (measure, costs with handoff_out when the turn runs here,
min_saving_pct, remind_every_tokens, reset_ratio; idle from the last main-conversation model call), with
on_hint=remind for --mode remind and on_hint=strict for --mode ideal. Call prices: cache_cliff.call_cost.
--prices: JSON {"prices": {"model": [in, w5m, w1h, hit]}, "output_prices": {"model": usd}} added on top.

After a hint switches the session:
  ideal   (strict) a handoff turn runs in the old session first (c re-written if the cache expired, else read
          warm, + H output tokens); then the next call is the fresh session's first call: it writes S+H + its
          own new input; later calls read (real read - off), off = context left behind.
  remind  the hint turn runs in the old session at its real cost; at the next prompt a handoff turn is
          added (c read warm + H output tokens), then the fresh session starts as in ideal.
  buggy   old replay logic, for comparison: the fresh first call also keeps the real call's cache writes.
Dedup (default on): an entry whose uuid was already seen in the transcript, or an assistant call whose
message.id was seen in an earlier segment, is dropped (first occurrence kept). A segment with a call that
has no price (e.g. <synthetic>) is skipped and reported (--unpriced drop keeps it without those calls).
summarize: pause distribution before hints, and the top single-hint sessions in remind mode, each checked
against decide() on the transcript cut at the hint prompt; writes top.md and a series CSV for the best one.
"""
import argparse, collections, csv, datetime, glob, hashlib, json, os, statistics, sys, time
from zoneinfo import ZoneInfo

TZ = [ZoneInfo('UTC')]   # set by --tz
base = lambda m: (m or '').split('[')[0]


def il(raw):
    t = datetime.datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    return t.astimezone(TZ[0]).strftime('%Y-%m-%d %H:%M:%S %Z')


def is_prompt(d):
    if d.get('type') != 'user' or d.get('isSidechain') or d.get('isMeta'): return False
    c = (d.get('message') or {}).get('content')
    if isinstance(c, str): return bool(c.strip())
    return isinstance(c, list) and any(isinstance(b, dict) and b.get('type') == 'text' for b in c) \
        and not any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in c)


def segments(cc, path, dedup):
    """[[entry]] split at compact_boundary. entry: ['p', epoch, last_epoch, raw_ts, last_raw] or
    ['c', epoch, model, usage, raw_ts]. Also returns removed calls {(seg, key): (model, usage, raw_ts)}."""
    segs, cur, keys, last, last_raw = [], [], {}, None, None
    seen_uuid, seen_mid, removed, dup_lines = set(), set(), {}, 0
    for line in open(path, encoding='utf-8', errors='ignore'):
        try: d = json.loads(line)
        except ValueError: continue
        if not isinstance(d, dict): continue
        uid, raw = d.get('uuid'), d.get('timestamp')
        m = d.get('message') if isinstance(d.get('message'), dict) else {}
        is_call = d.get('type') == 'assistant' and m.get('usage') and not d.get('isSidechain')
        k = (m.get('id') or uid) if is_call else None
        if dedup and uid:
            if uid in seen_uuid:
                dup_lines += 1
                if is_call and k not in keys: removed[(len(segs), k)] = (base(m.get('model')), m['usage'], raw)
                continue
            seen_uuid.add(uid)
        at = cc._ts(raw)
        if not d.get('isSidechain'):
            if d.get('type') == 'system' and d.get('subtype') == 'compact_boundary':
                segs.append(cur); cur, keys = [], {}
            elif is_prompt(d) and at is not None:
                cur.append(['p', at, last, raw, last_raw, uid])
            elif is_call and at is not None:
                if k in keys: keys[k][3] = m['usage']
                elif dedup and k in seen_mid:
                    removed[(len(segs), k)] = (base(m.get('model')), m['usage'], raw)
                    continue
                else:
                    keys[k] = ['c', at, base(m.get('model')), m['usage'], raw]; cur.append(keys[k]); seen_mid.add(k)
        if at is not None: last, last_raw = at, raw
    segs.append(cur)
    return segs, removed, dup_lines


def main_run(a):
    sys.path.insert(0, a.cc_path)
    import cache_cliff as cc
    env = {}
    s = cc.load_settings(env=env)
    s['on_hint'] = 'remind' if a.mode == 'remind' else 'strict'   # ideal = strict (strict_on any_hint)
    WHERE = cc.surface(s, {})
    if a.prices:
        extra = json.load(open(a.prices))
        s['prices'] = dict(s.get('prices') or {}, **extra.get('prices', {}))
        s['output_prices'] = dict(s.get('output_prices') or {}, **extra.get('output_prices', {}))
    H, N, MODE = s['handoff_tokens'], s['steps_ahead'], a.mode
    priced = lambda m: m in (s.get('prices') or {}) or m in cc.PRICES
    cost = lambda model, u: cc.call_cost(model, u, s)

    def out_price(model, n):
        o = (s.get('output_prices') or {}).get(model, cc.OUTPUT_PRICES.get(model))
        if not isinstance(o, (int, float)): o = next((v for up, v in o if up is None or n <= up), o[-1][1])
        return o

    def handoff_cost(model, c, cold=False, ttl=5):
        inp, w5, w1, hit = cc.rates(model, s, c)
        return (c * ((w1 if ttl >= 60 else w5) if cold else hit) + H * out_price(model, c)) / 1e6

    def sim_usage(u, off, first, fresh, ttl):
        v = dict(u); rd = u.get('cache_read_input_tokens') or 0
        if not first:
            v['cache_read_input_tokens'] = max(0, rd - off); return v
        if MODE == 'buggy':
            v['cache_read_input_tokens'] = 0
            cr = dict(u.get('cache_creation') or {})
            key = 'ephemeral_1h_input_tokens' if ttl >= 60 else 'ephemeral_5m_input_tokens'
            cr.setdefault('ephemeral_5m_input_tokens', cr.get('ephemeral_5m_input_tokens') or 0)
            cr.setdefault('ephemeral_1h_input_tokens', cr.get('ephemeral_1h_input_tokens') or 0)
            if not (u.get('cache_creation') or {}): cr['ephemeral_5m_input_tokens'] = u.get('cache_creation_input_tokens') or 0
            cr[key] += fresh
            v['cache_creation'] = cr
            v['cache_creation_input_tokens'] = (u.get('cache_creation_input_tokens') or 0) + fresh
            return v
        # fresh side pays S+H plus this call's new input only; nothing of the real call's writes/reads is kept
        new = max(0, cc.ctx(u) - off - fresh - (u.get('input_tokens') or 0))
        w = fresh + new
        v['cache_read_input_tokens'] = 0
        v['cache_creation'] = {'ephemeral_5m_input_tokens': 0 if ttl >= 60 else w, 'ephemeral_1h_input_tokens': w if ttl >= 60 else 0}
        v['cache_creation_input_tokens'] = w
        return v

    HINTS, rows = [], []
    unpriced_by_model = collections.defaultdict(lambda: [set(), 0])   # model -> [sessions, calls]
    t0 = time.time()
    files = sorted(glob.glob(os.path.join(os.path.expanduser(a.projects), '*', '*.jsonl')))
    for f in files:
        fname = os.path.basename(f)[:-6]
        sid = hashlib.sha256(os.path.basename(f).encode()).hexdigest()[:10]
        segs, removed, dup_lines = segments(cc, f, not a.no_dedup)
        r = collections.Counter(); models = collections.Counter(); first = None
        r['removed_calls'] = len(removed)
        r['removed_usd'] = sum(cost(m, u) or 0 for m, u, _ in removed.values())
        r['dup_lines'] = dup_lines
        last_call_at = last_call_raw = None; hinted = None   # plugin state per session (read_usage last, hinted_c)
        for si, seg in enumerate(segs):
            calls = [e for e in seg if e[0] == 'c']
            bad = [c for c in calls if not priced(c[2])]
            for c in bad:
                unpriced_by_model[c[2]][0].add(sid); unpriced_by_model[c[2]][1] += 1
            if bad:
                if a.unpriced == 'skip' or len(bad) == len(calls):
                    if len(bad) < len(calls):
                        r['skipped_segments'] += 1; r['skipped_calls'] += len(calls) - len(bad)
                        r['skipped_usd'] += sum(cost(c[2], c[3]) or 0 for c in calls if priced(c[2]))
                        r['skipped_synthetic'] += any(c[2] == '<synthetic>' for c in bad)
                    r['unpriced_calls'] += len(bad)
                    if calls: last_call_at, last_call_raw = calls[-1][1], calls[-1][4]   # skipped, but the cache still lives from it
                    continue
                r['unpriced_calls'] += len(bad)
                seg = [e for e in seg if e[0] == 'p' or priced(e[2])]
            off, sim, switch_next, ttl_sw = 0, [], None, 5
            pending = None; switched = False; step = 0; windows = []; hint_turn_calls = 0
            for e in seg:
                if e[0] == 'p':
                    if pending is not None and not hint_turn_calls: continue   # a 2nd prompt line before the hint turn ran: same turn
                    if pending is not None:        # remind: handoff turn, fresh session starts at this prompt
                        c_h, S_h, model_h, ttl_h, w_h = pending; pending = None
                        c_end = cc.ctx(sim[-1][2]) if sim else c_h
                        hc = handoff_cost(model_h, c_h if a.handoff_ctx == 'hint' else c_end)
                        r['cf'] += hc
                        for w in windows:
                            if w['left'] > 0: w['cf'] += hc; w['calls'].append(['handoff', c_h if a.handoff_ctx == 'hint' else c_end, 0.0, round(hc, 4), 0])
                        w_h['handoff_usd'] = hc; w_h['c_end'] = c_end; w_h['handoff_prompt_utc'] = e[3]
                        off += c_end - (S_h + H); switch_next = S_h + H; ttl_sw = ttl_h; sim = []
                        continue
                    if not sim: continue
                    c, S, miss, ttl, model = cc.measure([(x[0], x[1], x[2]) for x in sim], s)
                    if miss is None: continue
                    # as decide(): idle from the last main-conversation model call; remind math when the turn runs here
                    pause = (e[1] - (last_call_at or e[1])) / 60
                    runs_here = not cc.would_block(s, pause > ttl)
                    hout = cc.out_rate(model, s, c) if runs_here else None
                    pr_s, pr_f = cc.rates(model, s, c), cc.rates(model, s, S + H)
                    stay, fresh = cc.costs(c, S, H, N, miss, ttl, pause, pr_s, pr_f, s.get('price_multiplier') or 1.0, handoff_out=hout,
                                           out=cc.out_rate(model, s, c))
                    if hinted is not None and c < hinted * s['reset_ratio']: hinted = None
                    if c >= s['min_context_tokens'] and fresh < stay * (1 - (s.get('min_saving_pct') or 0) / 100) \
                            and (hinted is None or c >= hinted + s['remind_every_tokens']):
                        hinted = c
                        cw, src = cc.compact_window(model, s, {})
                        hint_text = cc.fmt_hint(s, WHERE, False, c, S, H, miss, ttl, pause, model, stay, fresh, cw, src,
                                                payoff=cc.payoff_steps(c, S, H, miss, ttl, pause, pr_s, pr_f, handoff_out=hout,
                                                                       out=cc.out_rate(model, s, c)), runs_here=runs_here)
                        r['switches'] += 1; switched = True
                        w = dict(sid=sid, fname=fname, model=model, seg=si, step=step + 1, c=c, S=S, miss=miss, ttl=ttl,
                                 pause_min=pause, prompt_utc=e[3], prev_utc=e[4], prev_call_utc=last_call_raw, pred_stay=stay, pred_fresh=fresh, cold=pause > ttl, hint_text=hint_text, prompt_line_uuid=e[5] if len(e) > 5 else None,
                                 left=N, real=0.0, cf=0.0, calls=[], clamped=0)
                        windows.append(w); HINTS.append(w)
                        if MODE == 'remind': pending = (c, S, model, ttl, w); hint_turn_calls = 0
                        else:            # strict: the handoff is written in the old session before the fresh one starts
                            hc = handoff_cost(model, c, pause > ttl, ttl)
                            r['cf'] += hc; w['cf'] += hc; w['handoff_usd'] = hc
                            w['calls'].append(['handoff', c, 0.0, round(hc, 4), 0])
                            for w0 in windows[:-1]:
                                if w0['left'] > 0: w0['cf'] += hc
                            off += c - (S + H); switch_next = S + H; ttl_sw = ttl; sim = []
                    continue
                at, model, u = e[1], e[2], e[3]; step += 1; last_call_raw = e[4]; last_call_at = at
                models[model] += 1; first = first or e[4]
                ac = cost(model, u); r['actual'] += ac
                if switched:
                    hint_turn_calls += 1
                    clamp = switch_next is None and (u.get('cache_read_input_tokens') or 0) < off   # real context fell below the cut
                    v = sim_usage(u, off, switch_next is not None, switch_next or 0, ttl_sw)
                    switch_next = None
                    b = cost(model, v)
                    r['after'] += ac; r['cf'] += b
                    sim.append((at, model, v))
                    for w in windows:
                        if w['left'] > 0:
                            w['real'] += ac; w['cf'] += b; w['left'] -= 1; w['clamped'] += clamp
                            w['calls'].append([step, cc.ctx(u), round(ac, 4), round(b, 4), cc.ctx(v)])
                            if 'first_call_utc' not in w: w['first_call_utc'] = e[4]
                else:
                    sim.append((at, model, u))
        if not models and not r['removed_calls'] and not r['skipped_segments']: continue
        rows.append(dict(id=sid, fname=fname, model=models.most_common(1)[0][0] if models else '', first=first, **{k: r[k] for k in ('actual','after','cf','switches','removed_calls','removed_usd','dup_lines','skipped_segments','skipped_calls','skipped_usd','skipped_synthetic','unpriced_calls')}))
    el = time.time() - t0
    tag = a.tag or a.mode
    os.makedirs(a.out, exist_ok=True)
    json.dump(rows, open(os.path.join(a.out, f'sessions-{tag}.json'), 'w'))
    json.dump(HINTS, open(os.path.join(a.out, f'hints-{tag}.json'), 'w'))
    with open(os.path.join(a.out, f'sessions-{tag}.csv'), 'w', newline='') as fh:
        wr = csv.writer(fh)
        wr.writerow(['session8', 'hash10', 'main_model', 'switches', 'actual_usd', 'after_usd', 'counterfactual_usd', 'saving_usd',
                     'removed_calls', 'removed_usd', 'skipped_segments', 'skipped_usd'])
        for r in rows:
            wr.writerow([r['fname'][:8], r['id'], r['model'], r['switches'], f"{r['actual']:.4f}", f"{r['after']:.4f}", f"{r['cf']:.4f}",
                         f"{r['after'] - r['cf']:.4f}", r['removed_calls'], f"{r['removed_usd']:.4f}", r['skipped_segments'], f"{r['skipped_usd']:.4f}"])
    L = [f"MODE {MODE} dedup={not a.no_dedup} unpriced={a.unpriced} prices={a.prices or 'cc-path code'} handoff_ctx={a.handoff_ctx} cc={cc.__file__}"]
    act = sum(r['actual'] for r in rows)
    L.append(f"files={len(files)} sessions={len(rows)} priced_actual=${act:,.2f}")
    rem = [r for r in rows if r['removed_calls']]
    L.append(f"dedup removed: calls={sum(r['removed_calls'] for r in rows)} usd=${sum(r['removed_usd'] for r in rows):,.2f} "
             f"files={len(rem)} dup_lines={sum(r['dup_lines'] for r in rows)}")
    sk = [r for r in rows if r['skipped_segments']]
    L.append(f"mixed segments skipped: {sum(r['skipped_segments'] for r in rows)} in {len(sk)} sessions, priced calls {sum(r['skipped_calls'] for r in rows)}, "
             f"${sum(r['skipped_usd'] for r in rows):,.2f}; with <synthetic>: {sum(r['skipped_synthetic'] for r in rows)}")
    for mdl, (ss, n) in sorted(unpriced_by_model.items(), key=lambda x: -x[1][1]):
        L.append(f"  unpriced model {mdl!r}: calls={n} sessions={len(ss)}")
    h = [r for r in rows if r['switches']]
    aft = sum(r['after'] for r in h); cf = sum(r['cf'] for r in h)
    for r in h: r['sv'] = r['after'] - r['cf']; r['pct'] = r['sv'] / r['after'] if r['after'] else 0
    los = [r for r in h if r['sv'] < 0]
    L.append(f"hinted={len(h)} switches={sum(r['switches'] for r in h)} after=${aft:,.2f} cf=${cf:,.2f} "
             f"saved=${aft - cf:,.2f} ({(aft - cf) / aft * 100 if aft else 0:.1f}%) losing_sessions={len(los)} ${sum(r['sv'] for r in los):,.2f}")
    h1 = [r for r in h if r['after'] >= 1]
    if h1: L.append(f"median per session (after>=$1, n={len(h1)}): {statistics.median(r['pct'] for r in h1) * 100:.1f}% "
                    f"${statistics.median(r['sv'] for r in h1):.2f}")
    hw = [x for x in HINTS if x['real'] > 0]
    for x in hw: x['sv'] = x['real'] - x['cf']; x['pct'] = x['sv'] / x['real']
    if hw:
        lh = [x for x in hw if x['sv'] < 0]
        bd = max(hw, key=lambda x: x['sv'])
        L.append(f"per hint, next {N} calls: n={len(hw)} median ${statistics.median(x['sv'] for x in hw):.3f} "
                 f"{statistics.median(x['pct'] for x in hw) * 100:.1f}%; losing hints {len(lh)} ${sum(x['sv'] for x in lh):,.2f}")
        L.append(f"  best$ ${bd['sv']:.2f} {bd['fname'][:8]} {bd['model']} seg {bd['seg']} step {bd['step']} ${bd['real']:.2f}->${bd['cf']:.2f}")
    cl = [x for x in HINTS if x.get('clamped')]
    L.append(f"hint windows where the real cache read fell below the cut (fresh read clamped at 0): {len(cl)} of {len(HINTS)}, "
             f"their saving ${sum(x['real'] - x['cf'] for x in cl):,.2f}")
    L.append(f"elapsed {el:.0f}s")
    open(os.path.join(a.out, f'stats-{tag}.txt'), 'w').write('\n'.join(L) + '\n')
    print('\n'.join(L))


def main_summarize(a):
    """Pause distribution before hints, and the top single-hint sessions in remind mode (no removed duplicate
    calls, no skipped segment), each checked against cache_cliff.decide() on the transcript cut at the prompt."""
    import tempfile
    sys.path.insert(0, a.cc_path)
    import cache_cliff as cc
    sfx = a.tag_suffix
    load = lambda n: json.load(open(os.path.join(a.out, n)))
    utc = lambda raw: datetime.datetime.fromisoformat(raw.replace('Z', '+00:00')).timestamp()
    out = ['## Pause before hints (idle since the last main-conversation model call)', '',
           '| mode | hints | < 1 min | 1-5 min | 5-60 min | > 60 min | cache expired (pause > TTL) | TTL 5 / 60 |', '|---|---|---|---|---|---|---|---|']
    for mode in ('ideal', 'remind'):
        h = load(f'hints-{mode}{sfx}.json'); pz = [x['pause_min'] for x in h]
        out.append(f"| {mode} | {len(h)} | {sum(p < 1 for p in pz)} | {sum(1 <= p < 5 for p in pz)} | {sum(5 <= p < 60 for p in pz)} | "
                   f"{sum(p >= 60 for p in pz)} | {sum(x['cold'] for x in h)} | {sum(x['ttl'] < 60 for x in h)} / {sum(x['ttl'] >= 60 for x in h)} |")
    rows = {r['fname']: r for r in load(f'sessions-remind{sfx}.json')}
    hr, hi = load(f'hints-remind{sfx}.json'), load(f'hints-ideal{sfx}.json')
    n = collections.Counter(x['fname'] for x in hr)
    cand = [x for x in hr if n[x['fname']] == 1 and x['real'] > 0 and not x.get('clamped') and not rows[x['fname']]['removed_calls']
            and not rows[x['fname']]['skipped_segments']]
    top = sorted(cand, key=lambda x: -(x['real'] - x['cf']))[:a.top]
    out += ['', f'## Top {a.top} single-hint sessions, remind mode', '',
            '| session | model | seg/step | hint prompt (local) | last model call (local) | idle min | cache | c | S | calls | stay $ | fresh $ remind | fresh $ ideal (step) | plugin stay/fresh | decide() |',
            '|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|']
    s = cc.load_settings(env={}); s['on_hint'] = 'remind'
    texts = []
    for x in top:
        ys = [z for z in hi if z['fname'] == x['fname'] and z['seg'] == x['seg']]
        y = min(ys, key=lambda z: abs(z['step'] - x['step'])) if ys else None
        # cross-check: the real plugin on the transcript as it was when the prompt arrived
        src = glob.glob(os.path.join(os.path.expanduser(a.projects), '*', x['fname'] + '.jsonl'))[0]
        with tempfile.TemporaryDirectory() as td:
            tp = os.path.join(td, 't.jsonl')
            with open(src, encoding='utf-8', errors='ignore') as f, open(tp, 'w', encoding='utf-8') as g:
                for line in f:
                    if x.get('prompt_line_uuid') and f'"uuid":"{x["prompt_line_uuid"]}"' in line.replace(' ', ''): break
                    g.write(line)
            msg, log = cc.decide({'transcript_path': tp}, s, now=utc(x['prompt_utc']), state={}, env={})
        same = 'hint, same text' if msg == x['hint_text'] else ('hint, text differs' if msg else 'no hint')
        texts.append((x, msg, log))
        out.append(f"| {x['fname'][:8]} | {x['model']} | {x['seg']}/{x['step']} | {il(x['prompt_utc'])} (`{x['prompt_utc']}`) | "
                   f"{il(x['prev_call_utc'])} (`{x['prev_call_utc']}`) | {x['pause_min']:.1f} | {'expired' if x['cold'] else 'warm'} (TTL {x['ttl']}) | "
                   f"{x['c']:,} | {x['S']:,} | {sum(1 for c in x['calls'] if c[0] != 'handoff')} | ${x['real']:.2f} | ${x['cf']:.2f} | "
                   f"{'$%.2f (%d)' % (y['cf'], y['step']) if y else '-'} | ${x['pred_stay']:.2f} / ${x['pred_fresh']:.2f} | {same} |")
    out += ['', '### Hint text as the code prints it (fmt_hint, surface ' + cc.surface(s, {}) + ')']
    for x, msg, log in texts:
        out += ['', f"**{x['fname'][:8]}** (decide log: `{log}`)", '', '```', x['hint_text'], '```']
    if top:
        x = top[0]; p = os.path.join(a.out, f"series-remind-{x['fname'][:8]}.csv")
        with open(p, 'w', newline='') as fh:
            w = csv.writer(fh); w.writerow(['step', 'context_tokens', 'real_cost_usd', 'fresh_usd', 'fresh_context_tokens'])
            for c in x['calls']: w.writerow(c)
        out.append(f"\nseries {os.path.basename(p)}: real ${x['real']:.4f} fresh ${x['cf']:.4f} (the handoff row is the handoff turn)")
    open(os.path.join(a.out, f'top{sfx}.md'), 'w').write('\n'.join(out) + '\n')
    print('\n'.join(out))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['run', 'summarize'])
    ap.add_argument('--projects', default='~/.claude/projects')
    ap.add_argument('--cc-path', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--mode', choices=['buggy', 'ideal', 'remind'], default='remind')
    ap.add_argument('--no-dedup', action='store_true')
    ap.add_argument('--unpriced', choices=['skip', 'drop'], default='skip')
    ap.add_argument('--prices')
    ap.add_argument('--handoff-ctx', choices=['hint', 'end'], default='hint')
    ap.add_argument('--tag')
    ap.add_argument('--tag-suffix', default='')
    ap.add_argument('--top', type=int, default=5)
    ap.add_argument('--tz', default='UTC', help='time zone for the tables, e.g. Asia/Jerusalem')
    a = ap.parse_args()
    TZ[0] = ZoneInfo(a.tz)
    (main_run if a.cmd == 'run' else main_summarize)(a)
