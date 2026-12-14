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

Where there is no usable transcript (Claude Projects threads, some hosted sessions), C is estimated from
the characters that entered the context, counted by the same script on PostToolUse, Stop and the prompt.
In Projects there is no /clear or /compact, so the hint says to continue in a new thread instead.

Output diet (optional, on by default): at session start Claude gets a short rule — long answers and long
command output go to a file, the chat gets a summary and the path; after a tool returns more than
`big_tool_output_chars`, Claude gets a one-line nudge. All thresholds and texts are settings.

Modes (argv[1]): prompt (default, UserPromptSubmit), tool (PostToolUse), stop (Stop), start (SessionStart);
reset is an alias of start kept for old hook files.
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
    'show_to': 'auto',          # 'user' (systemMessage), 'model' (additionalContext), 'both'; auto = both, model in Projects
    'surface': 'auto',          # 'cli' (/clear, /compact) or 'project' (new thread only); auto = detect
    'chars_per_token': 3.0,     # estimate only (no transcript): characters per token of tool output and messages
    'default_model': 'claude-opus-5-5',
    'output_diet': True,        # session-start rule + nudge after big tool output
    'long_output_chars': 3000,  # "long": answers or output above this go to a file, the chat gets a summary + path
    'big_tool_output_chars': 10000,  # nudge after a single tool result above this
    'diet_remind_chars': 100000,     # nudge again only after this many more characters came from tools
    'search_tool': 'the Grep tool (ripgrep) or rg',  # what the rule recommends for reading only the needed lines
    'diet_ignore_tools': [],    # tool names never nudged, e.g. ["Read"]
    'diet_rule': '',
    'binary_chars': 5000,       # attachment whose pixel size can't be read (PDF, unknown format): counts as this many characters            # replace the whole session-start rule; {long} and {search} are filled in
    'log_file': '',             # optional path: one line per run (C, pause, sums, decision)
    'prices': {},               # override or add models: {"model-id": [input, w5m, w1h, hit]}
}

STATE_DIR = os.path.join(os.path.expanduser('~'), '.claude', 'cache-cliff')
UNMEASURED_S = {'cli': 30000, 'project': 60000}    # fresh-start context when nothing can be measured
UNMEASURED_TTL = {'cli': 5, 'project': 60}


def surface(s, env=os.environ):
    if s.get('surface') in ('cli', 'project'): return s['surface']
    if env.get('CLAUDE_CODE_ENTRYPOINT') == 'remote_projects' or env.get('CLAUDE_CODE_PROJECTS_SESSION') == '1':
        return 'project'
    return 'cli'


def state_path(sid):
    safe = ''.join(ch for ch in str(sid) if ch.isalnum() or ch in '-_')[:80] or 'default'
    return os.path.join(STATE_DIR, safe + '.json')


def load_state(sid):
    try:
        with open(state_path(sid), encoding='utf-8') as f: return json.load(f)
    except (OSError, ValueError): return {}


def save_state(sid, st):
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        p = state_path(sid)
        with open(p + '.tmp', 'w', encoding='utf-8') as f: json.dump(st, f)
        os.replace(p + '.tmp', p)
    except OSError: pass


BINARY_TYPES = ('image', 'document', 'file', 'pdf', 'audio')


def _looks_binary(t):
    """A long run of base64 with no whitespace is an attachment, not text the model reads as tokens."""
    if len(t) < 4096: return False
    sample = t[:2048]
    return ' ' not in sample and '\n' not in sample and all(c.isalnum() or c in '+/=_-' for c in sample)


def image_tokens(b64):
    """Token cost of a base64 PNG/JPEG/GIF/WebP from its pixel size, per Anthropic's vision docs:
    tokens ≈ width × height / 750 after downscaling to a long edge of 1568 px and ~1.15 megapixels.
    None if the format or size can't be read."""
    import base64, math, struct
    try: raw = base64.b64decode(b64[:87384] + '=' * (-len(b64[:87384]) % 4), validate=False)
    except (ValueError, TypeError): return None
    w = h = None
    if raw[:8] == b'\x89PNG\r\n\x1a\n' and len(raw) >= 24: w, h = struct.unpack('>II', raw[16:24])
    elif raw[:6] in (b'GIF87a', b'GIF89a') and len(raw) >= 10: w, h = struct.unpack('<HH', raw[6:10])
    elif raw[:4] == b'RIFF' and raw[8:12] == b'WEBP' and raw[12:16] == b'VP8X' and len(raw) >= 30:
        w = 1 + int.from_bytes(raw[24:27], 'little'); h = 1 + int.from_bytes(raw[27:30], 'little')
    elif raw[:2] == b'\xff\xd8':
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF: i += 1; continue
            m, n = raw[i + 1], struct.unpack('>H', raw[i + 2:i + 4])[0]
            if m in (0xC0, 0xC1, 0xC2): h, w = struct.unpack('>HH', raw[i + 5:i + 9]); break
            i += 2 + n
    if not w or not h: return None
    k = min(1.0, 1568 / max(w, h), math.sqrt(1_150_000 / (w * h)))
    return max(1, math.ceil((w * k) * (h * k) / 750))


def size(x, binary_chars=5000, chars_per_token=3.0):
    """Characters that reach the model's context. Images and other attachments count as `binary_chars`
    (their token cost is fixed-ish), not as the length of their base64."""
    if x is None: return 0
    if isinstance(x, str):
        if not _looks_binary(x): return len(x)
        t = image_tokens(x)
        return int(t * chars_per_token) if t else binary_chars
    if isinstance(x, dict):
        blobs = [v for v in x.values() if isinstance(v, str) and _looks_binary(v)]
        if blobs: return sum(size(b, binary_chars, chars_per_token) for b in blobs)
        if str(x.get('type', '')).lower() in BINARY_TYPES:
            inner = [size(v, binary_chars, chars_per_token) for v in x.values() if isinstance(v, (dict, list))]
            return sum(inner) if inner else binary_chars
        return sum(len(str(k)) + size(v, binary_chars, chars_per_token) for k, v in x.items())
    if isinstance(x, (list, tuple)): return sum(size(v, binary_chars, chars_per_token) for v in x)
    return len(str(x))


def tally(st, chars, now):
    st['chars'] = int(st.get('chars') or 0) + int(chars)
    st['last'] = now


def load_settings(env=os.environ):
    s = dict(DEFAULTS)
    for path in (os.path.join(os.path.expanduser('~'), '.claude', 'cache-cliff.json'),
                 os.path.join(env.get('CLAUDE_PROJECT_DIR', '.'), '.claude', 'cache-cliff.json')):
        try:
            with open(path, encoding='utf-8') as f: s.update(json.load(f))
        except (OSError, ValueError): pass
    for k, v in DEFAULTS.items():   # plugin options (/config) win over files; CACHE_CLIFF_* env wins over all
        e = env.get('CACHE_CLIFF_' + k.upper()) or env.get('CLAUDE_PLUGIN_OPTION_' + k.upper())
        if e in (None, '') or isinstance(v, dict): continue
        try:
            if isinstance(v, bool): s[k] = e.strip().lower() in ('1', 'true', 'yes', 'on')
            elif isinstance(v, (int, float)): s[k] = type(v)(float(e))
            elif isinstance(v, list): s[k] = [x.strip() for x in e.split(',') if x.strip()]
            else: s[k] = e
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


def advice(where):
    if where == 'project':
        return ('If the task is long: finish the current action, write a short handoff (done / left / key files) '
                'and continue in a new thread with it. Short task left? Just finish here.')
    return ('If the task is long: finish the current action, write a short handoff (done / left / key files), '
            'then /clear and paste it — or /compact. Short task left? Just finish here.')


def decide(ev, s, now=None, state=None, env=os.environ):
    """Returns (message or None, log line). `state` is this session's dict and is updated in place."""
    now = now or time.time()
    st = state if state is not None else {}
    where = surface(s, env)
    path = ev.get('transcript_path') or ''
    calls, last = (read_usage(path) if path and os.path.exists(path) else ([], None))
    if calls:
        c, S, miss, ttl, model = measure(calls, s)
        est = False
    else:   # no transcript usage: estimate from what this script counted
        if not st.get('chars'): return None, 'no transcript, nothing counted yet'
        S = s['fresh_start_tokens'] or UNMEASURED_S[where]
        c = int(S + st['chars'] / (s['chars_per_token'] or 3.0))
        miss = s['miss_rate'] or s['miss_rate_fallback']
        ttl = s['cache_ttl_minutes'] or UNMEASURED_TTL[where]
        model = s['default_model']
        last, est = st.get('prev_last'), True
    pause = (now - (last or now)) / 60
    stay, fresh = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, pause, rates(model, s))
    hinted = st.get('hinted_c')
    if hinted is not None and c < hinted * 0.5: hinted = None      # compacted or cleared since
    go = c >= s['min_context_tokens'] and stay > fresh and (hinted is None or c >= hinted + s['remind_every_tokens'])
    line = (f'{where} {"est" if est else "measured"} C={c} S={S} miss={miss:.3f} ttl={ttl} pause={pause:.0f}m '
            f'model={model} stay=${stay:.2f} fresh=${fresh:.2f} hint={int(go)}')
    if not go: return None, line
    st['hinted_c'], st['hinted_at'] = c, now
    cold = f'The cache expired ({int(pause)} min idle), so this turn re-writes it. ' if pause > ttl else ''
    how = 'estimated, no transcript here' if est else 'measured'
    msg = (f'🧗 cache-cliff: {cold}This session re-reads ~{c // 1000}k tokens per step ({how}). '
           f'The next ~{s["steps_ahead"]} steps cost ~${stay:.2f} here vs ~${fresh:.2f} in a fresh session '
           f'(list prices, {model}). ' + advice(where))
    return msg, line


DIET_RULE = ('Keep this session cheap: every token in the context is re-read on every step. When an answer or a '
             'command output would be longer than {long} characters, write it to a file and put only a short summary '
             'and the file path in the chat. For long command output, redirect it to a file and read only the lines '
             'you need with {search}. Read a document in full only when its exact content matters.')


def diet_rule(s):
    t = s.get('diet_rule') or DIET_RULE
    try: return t.format(long=s['long_output_chars'], search=s['search_tool'])
    except (KeyError, IndexError, ValueError): return t


def diet_nudge(ev, st, s, chars):
    """One-line nudge after a big tool result, rate-limited by diet_remind_chars."""
    if not s.get('output_diet') or ev.get('tool_name') in (s.get('diet_ignore_tools') or []): return None
    if chars < s['big_tool_output_chars']: return None
    last = st.get('nudged_at_chars')
    if last is not None and st.get('chars', 0) - last < s['diet_remind_chars']: return None
    st['nudged_at_chars'] = st.get('chars', 0)
    return (f'cache-cliff: that {ev.get("tool_name") or "tool"} result was ~{chars // 1000}k characters and is now '
            f're-read on every step. Next time write long output to a file and read only what you need with '
            f'{s["search_tool"]}; keep chat replies under {s["long_output_chars"]} characters with a file link for the rest.')


def main():
    try:
        mode = sys.argv[1] if len(sys.argv) > 1 else 'prompt'
        ev = json.load(sys.stdin)
        sid = ev.get('session_id') or ev.get('transcript_path') or 'default'
        st = load_state(sid)
        now = time.time()
        if mode in ('start', 'reset'):          # SessionStart: new, resumed, compacted or cleared
            if ev.get('source') in ('compact', 'clear') or mode == 'reset':
                st = {'last': now}              # context is small again: restart the count and the hint
            save_state(sid, st)
            s = load_settings()
            if s.get('output_diet'):
                print(json.dumps({'hookSpecificOutput': {'hookEventName': 'SessionStart',
                                                         'additionalContext': diet_rule(s)}}, ensure_ascii=False))
            return
        if mode == 'tool':
            s = load_settings()
            b, cpt = s['binary_chars'], s['chars_per_token'] or 3.0
            chars = size(ev.get('tool_input'), b, cpt) + size(ev.get('tool_response'), b, cpt)
            tally(st, chars, now)
            nudge = diet_nudge(ev, st, s, size(ev.get('tool_response'), b, cpt))
            save_state(sid, st)
            if nudge:
                print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse',
                                                         'additionalContext': nudge}}, ensure_ascii=False))
            return
        if mode == 'stop':
            tally(st, size(ev.get('last_assistant_message')), now)
            save_state(sid, st)
            return
        s = load_settings()
        st['prev_last'] = st.get('last')
        tally(st, size(ev.get('prompt')), now)
        msg, line = decide(ev, s, now=now, state=st)
        save_state(sid, st)
        if s.get('log_file'):
            try:
                with open(os.path.expanduser(s['log_file']), 'a', encoding='utf-8') as f:
                    f.write(time.strftime('%Y-%m-%dT%H:%M:%SZ ', time.gmtime()) + line + '\n')
            except OSError: pass
        if not msg: return
        show = s['show_to']
        if show not in ('user', 'model', 'both'): show = 'model' if surface(s) == 'project' else 'both'
        out = {}
        if show in ('user', 'both'): out['systemMessage'] = msg
        if show in ('model', 'both'):
            out['hookSpecificOutput'] = {'hookEventName': 'UserPromptSubmit', 'additionalContext': msg}
        print(json.dumps(out, ensure_ascii=False))
    except Exception:
        pass   # a hint is never worth a broken prompt


if __name__ == '__main__':
    main()
