#!/usr/bin/env python3
"""cache-cliff: tells you when your long Claude Code session costs more than starting fresh.

Every turn Claude Code re-reads the whole conversation. The prompt cache makes that cheap, but not free:
a cache hit still costs 5-10% of input, a part of the context is re-written on every step, and after the
cache TTL expires (5 min or 1 h) the next step re-writes *everything* at 1.25-2x the input price.
This hook runs on every prompt (UserPromptSubmit), reads the session transcript, and compares:

  stay  = C * (first + (N-1) * step)        C = context the session re-reads now
  fresh = (S+H) * (w + (N-1) * step)        S = context of a fresh session, H = handoff note
  step  = (1-miss) * r + miss * w           r = cache-hit price, w = cache-write price (both / input price)
  first = w if the cache has expired, else step

When `stay > fresh` it shows one hint (to you, to the model, or both). Pure Python, no dependencies,
no network, never blocks a prompt. Settings: see DEFAULTS and README.md.
"""
import datetime, json, os, sys, time

# Anthropic list prices, USD per million tokens: input, 5m cache write, 1h cache write, cache hit.
# Source: Anthropic pricing table (checked 2026-12-14). Unknown models fall back to `default_model`.
PRICES = {
    'claude-fable-5-2':  (8.00, 10.00, 16.00, 0.20),
    'claude-opus-5-5':   (4.00, 5.00, 8.00, 0.20),
    'claude-sonnet-5-5': (2.00, 2.50, 4.00, 0.10),
    'claude-haiku-5-5':  (0.10, 0.125, 0.20, 0.01),
}

DEFAULTS = {
    'steps_ahead': 10,          # N: how many more steps you expect in this task
    'fresh_start_tokens': 0,    # S: 0 = measure from this session's first model call
    'handoff_tokens': 4000,     # H: size of the note you carry into the fresh session
    'miss_rate': 0,             # share of context re-written per warm step; 0 = measure from this session
    'miss_rate_fallback': 0.021,  # used until the session has enough calls (measured on ~25B cached tokens)
    'cache_ttl_minutes': 0,     # 0 = detect from usage (1h writes seen -> 60, else 5)
    'remind_every_tokens': 50000,  # hint again only after the context grew this much since the last hint
    'min_context_tokens': 30000,   # never hint below this
    'show_to': 'both',          # 'user' (systemMessage), 'model' (additionalContext) or 'both'
    'default_model': 'claude-opus-5-5',
    'log_file': '',             # optional path: one line per run (C, pause, sums, decision)
    'prices': {},               # override or add models: {"model-id": [input, w5m, w1h, hit]}
}

STATE = os.path.join(os.path.expanduser('~'), '.claude', 'cache-cliff-state.json')


def load_settings(env=os.environ):
    s = dict(DEFAULTS)
    for path in (os.path.join(os.path.expanduser('~'), '.claude', 'cache-cliff.json'),
                 os.path.join(env.get('CLAUDE_PROJECT_DIR', '.'), '.claude', 'cache-cliff.json')):
        try:
            with open(path, encoding='utf-8') as f: s.update(json.load(f))
        except (OSError, ValueError): pass
    for k, v in DEFAULTS.items():   # plugin options (/config) win over files; CACHE_CLIFF_* env wins over all
        e = env.get('CACHE_CLIFF_' + k.upper()) or env.get('CLAUDE_PLUGIN_OPTION_' + k.upper())
        if e not in (None, '') and not isinstance(v, dict):
            try: s[k] = type(v)(float(e)) if isinstance(v, (int, float)) else e
            except ValueError: pass
    return s


def _ts(s):
    try: return datetime.datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except ValueError: return None


def read_usage(path):
    """Model calls of the main conversation since the last compaction: [(epoch, model, usage)], last line epoch."""
    calls, seen, last = [], {}, None
    with open(path, encoding='utf-8', errors='ignore') as f:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            at = _ts(d.get('timestamp'))
            if at is not None: last = at
            if d.get('isSidechain'): continue
            if d.get('type') == 'system' and d.get('subtype') == 'compact_boundary':
                calls, seen = [], {}
                continue
            m = d.get('message') or {}
            if d.get('type') != 'assistant' or not m.get('usage') or at is None: continue
            key = m.get('id') or d.get('uuid')
            if key in seen: calls[seen[key]] = (at, m.get('model') or '', m['usage'])
            else: seen[key] = len(calls); calls.append((at, m.get('model') or '', m['usage']))
    return calls, last


def ctx(u):
    return (u.get('input_tokens') or 0) + (u.get('cache_read_input_tokens') or 0) + (u.get('cache_creation_input_tokens') or 0)


def rates(model, s):
    p = (s.get('prices') or {}).get(model) or PRICES.get(model) or \
        (s.get('prices') or {}).get(s['default_model']) or PRICES[s['default_model']]
    return p


def measure(calls, s):
    """C, S, miss, ttl, model from the transcript calls."""
    at, model, u = calls[-1]
    c = ctx(u)
    first = ctx(calls[0][2])
    S = s['fresh_start_tokens'] or first
    read = sum(x[2].get('cache_read_input_tokens') or 0 for x in calls[1:])
    write = sum(x[2].get('cache_creation_input_tokens') or 0 for x in calls[1:])
    miss = s['miss_rate'] or (write / (read + write) if len(calls) >= 10 and read + write else s['miss_rate_fallback'])
    h1 = any(((x[2].get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0) > 0 for x in calls)
    ttl = s['cache_ttl_minutes'] or (60 if h1 else 5)
    return c, S, miss, ttl, model.split('[')[0]


def costs(c, S, H, n, miss, ttl, pause_min, price):
    inp, w5, w1, hit = price
    w = (w1 if ttl >= 60 else w5) / inp
    r = hit / inp
    step = (1 - miss) * r + miss * w
    first = w if pause_min > ttl else step
    stay = c * (first + (n - 1) * step)
    fresh = (S + H) * (w + (n - 1) * step)
    return stay * inp / 1e6, fresh * inp / 1e6     # USD


def decide(ev, s, now=None, state=None):
    """Returns (message or None, log line)."""
    now = now or time.time()
    path = ev.get('transcript_path') or ''
    if not path or not os.path.exists(path): return None, 'no transcript'
    calls, last = read_usage(path)
    if not calls: return None, 'no usage yet'
    c, S, miss, ttl, model = measure(calls, s)
    pause = (now - (last or now)) / 60
    stay, fresh = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, pause, rates(model, s))
    sid = ev.get('session_id') or path
    st = state if state is not None else {}
    hinted = (st.get(sid) or {}).get('hinted_c')
    if hinted is not None and c < hinted * 0.5: hinted = None      # compacted or cleared since
    go = c >= s['min_context_tokens'] and stay > fresh and (hinted is None or c >= hinted + s['remind_every_tokens'])
    line = f'C={c} S={S} miss={miss:.3f} ttl={ttl} pause={pause:.0f}m model={model} stay=${stay:.2f} fresh=${fresh:.2f} hint={int(go)}'
    if not go: return None, line
    st[sid] = {'hinted_c': c, 'at': now}
    cold = f'The cache expired ({int(pause)} min idle), so this turn re-writes it. ' if pause > ttl else ''
    msg = (f'🧗 cache-cliff: {cold}This session re-reads ~{c // 1000}k tokens per step. '
           f'The next ~{s["steps_ahead"]} steps cost ~${stay:.2f} here vs ~${fresh:.2f} in a fresh session '
           f'(list prices, {model}). If the task is long: finish the current action, write a short handoff '
           '(done / left / key files), then /clear and paste it — or /compact. Short task left? Just finish here.')
    return msg, line


def main():
    try:
        ev = json.load(sys.stdin)
        s = load_settings()
        try:
            with open(STATE, encoding='utf-8') as f: state = json.load(f)
        except (OSError, ValueError): state = {}
        msg, line = decide(ev, s, state=state)
        if s.get('log_file'):
            try:
                with open(os.path.expanduser(s['log_file']), 'a', encoding='utf-8') as f:
                    f.write(time.strftime('%Y-%m-%dT%H:%M:%SZ ', time.gmtime()) + line + '\n')
            except OSError: pass
        if not msg: return
        try:
            os.makedirs(os.path.dirname(STATE), exist_ok=True)
            with open(STATE + '.tmp', 'w', encoding='utf-8') as f: json.dump(state, f)
            os.replace(STATE + '.tmp', STATE)
        except OSError: pass
        out = {}
        if s['show_to'] in ('user', 'both'): out['systemMessage'] = msg
        if s['show_to'] in ('model', 'both'):
            out['hookSpecificOutput'] = {'hookEventName': 'UserPromptSubmit', 'additionalContext': msg}
        print(json.dumps(out, ensure_ascii=False))
    except Exception:
        pass   # a hint is never worth a broken prompt


if __name__ == '__main__':
    main()
