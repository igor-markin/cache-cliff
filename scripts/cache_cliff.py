#!/usr/bin/env python3
"""cache-cliff: tells you when your long Claude Code session costs more than starting fresh.

Every turn Claude Code re-reads the whole conversation. The prompt cache makes that cheap, but not free:
a cache hit still costs 2.5-10% of input (pricing page), a part of the context is re-written on every step, and after the
cache TTL expires (5 min or 1 h) the next step re-writes *everything* at 1.25-2x the input price.
This hook runs on every prompt (UserPromptSubmit), reads the session transcript, and compares:

  stay  = C * (first + (N-1) * step)        C = context the session re-reads now
  fresh = (S+H) * (w + (N-1) * step)        S = context of a fresh session, H = handoff note
  step  = (1-miss) * r + miss * w           r = cache-hit price, w = cache-write price (both / input price)
  first = w if the cache has expired, else step

When `stay > fresh` it shows one hint (to you, to the model, or both). Pure Python, no dependencies,
no network, never blocks a prompt. Settings: see DEFAULTS and README.md.

Where there is no usable transcript (Claude Projects threads), nothing can be measured, so there is no
break-even hint unless you turn on `estimate_without_transcript` and give your own `chars_per_token` and
`fresh_start_tokens`; the hint then says ESTIMATE. In Projects there is no /clear or /compact, so the hint
says to continue in a new thread instead. Images count by Anthropic's documented 28x28 px patch rule.

Output diet (optional, on by default): at session start Claude gets a short rule — long answers and long
command output go to a file, the chat gets a summary and the path; after a tool returns more than
`big_tool_output_chars`, Claude gets a one-line nudge. All thresholds and texts are settings.

Modes (argv[1]): prompt (default, UserPromptSubmit), tool (PostToolUse), stop (Stop), start (SessionStart);
reset is an alias of start kept for old hook files.
"""
import datetime, glob, hashlib, json, os, sys, time

# Anthropic list prices, USD per million tokens: (input, 5m cache write, 1h cache write, cache hit).
# Source: https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-14).
# A model may have tiers by prompt length (input + cache reads + cache writes of one request):
# [(up_to_tokens, prices), ..., (None, prices)]. Unknown models use `default_model`.
PRICES = {
    'claude-fable-5-2':  [(None, (8.00, 10.00, 16.00, 0.20))],
    'claude-fable-5-1':  [(None, (10.00, 12.50, 20.00, 0.25))],
    'claude-opus-5-5':   [(None, (4.00, 5.00, 8.00, 0.20))],
    'claude-sonnet-5-5': [(None, (2.00, 2.50, 4.00, 0.10))],
    'claude-haiku-5-5':  [(100_000, (0.10, 0.125, 0.20, 0.01)), (None, (0.50, 0.625, 1.00, 0.05))],
}

# Output prices, USD per million tokens, same source and date; Haiku 5.5 by prompt-length tier.
OUTPUT_PRICES = {'claude-fable-5-2': 40.00, 'claude-fable-5-1': 50.00, 'claude-opus-5-5': 20.00,
                 'claude-sonnet-5-5': 10.00, 'claude-haiku-5-5': [(100_000, 0.50), (None, 2.50)]}

# Context window in tokens. Source: https://platform.claude.com/docs/en/about-claude/models/overview (checked 2026-12-14).
CONTEXT_WINDOWS = {'claude-fable-5-2': 1_000_000, 'claude-fable-5-1': 1_000_000, 'claude-opus-5-5': 1_000_000,
                   'claude-sonnet-5-5': 1_000_000, 'claude-haiku-5-5': 1_000_000}

# Claude Code compacts before the window: on current models with a native 1M window the default `auto` is 400K.
# Source: https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model (checked 2026-12-14).
AUTO_COMPACT = {m: 400_000 for m in CONTEXT_WINDOWS}
DISABLED_1M_WINDOW = 200_000   # CLAUDE_CODE_DISABLE_1M_CONTEXT=1: "compact at the 200K boundary" (same page)

# Every default is either documented by Anthropic (doc link), measured from your own session, or your choice.
DEFAULTS = {
    # --- Your choices: what "worth moving" and "long" mean to you ---
    'steps_ahead': 10,          # N: how many more steps you expect in this task
    'handoff_tokens': 4000,     # H: size of the note you carry into the fresh session
    'remind_every_tokens': 50000,  # hint again only after the context grew this much since the last hint
    'min_context_tokens': 30000,   # never hint below this
    'reset_ratio': 0.5,         # context fell below this share of the last hint -> it was compacted, hint anew
    'miss_rate_min_calls': 10,  # measure the miss rate only after this many model calls; no hint before
    'on_hint': 'remind',        # 'remind': show the hint, the message goes on; 'block': stop the message once, resend to go on
    'block_on': 'any_hint',     # with on_hint=block: 'any_hint', or 'cache_expired' (only after idle longer than the TTL)
    'show_to': 'auto',          # 'user' (systemMessage), 'model' (additionalContext), 'both'; auto = both, model in Projects
    'surface': 'auto',          # 'cli' (/clear, /compact) or 'project' (new thread only); auto = detect
    'default_model': 'claude-opus-5-5',  # prices used when the transcript names no known model
    'output_diet': True,        # session-start rule + nudge after big tool output
    'long_output_chars': 3000,  # "long": answers or output above this go to a file, the chat gets a summary + path
    'big_tool_output_chars': 10000,  # nudge after a single tool result above this many characters
    'diet_remind_chars': 100000,     # nudge again only after this many more characters came from tools
    'search_tool': 'the Grep tool (ripgrep) or rg',  # what the rule recommends for reading only the needed lines
    'diet_ignore_tools': [],    # tool names never nudged, e.g. ["Read"]
    'diet_rule': '',            # replace the whole session-start rule; {long} and {search} are filled in
    'trim_big_output': True,    # Bash only: a result above big_tool_output_chars goes to a file; Claude sees
                                # its first and last long_output_chars/2 characters and the file path
    'output_dir': '',
    'work_dir': '.claude/cache-cliff/work',  # where the clean-worker agent saves results; relative = under the project           # where trimmed output is saved; '' = ~/.claude/cache-cliff/out
    'stats_line': True,         # after each reply: one line with context, cache, this turn's and the session's cost
    'advice_cli': ('If the task is long: finish the current action, write a short handoff (done / left / key files), '
                   'then /clear and paste it — or /compact. The /cache-cliff:handoff command writes it for you. '
                   'Short task left? Just finish here.'),
    'advice_project': ('If the task is long: finish the current action, write a short handoff (done / left / key files) '
                       'and continue in a new thread with it. Short task left? Just finish here.'),
    'handoff_prompt': ('Write a handoff so a fresh session can continue this task without this conversation. Keep it under '
                       '{handoff_tokens} tokens (setting handoff_tokens). Sections: Goal; Done; Left, in order; Key files, '
                       'commands and links; Decisions and constraints; Open questions. Facts only, no history. Save it to '
                       '{work_dir}/handoff.md and reply with only the file path and one line on what is left.'),
    'log_file': '',             # optional path: one line per run (C, pause, sums, decision)
    # --- Measured from your session's transcript; set only to override the measurement ---
    'fresh_start_tokens': 0,    # S: 0 = the context of this session's first model call
    'miss_rate': 0,             # share of warm-step context re-written; 0 = measured (cache writes / (reads + writes))
    'cache_ttl_minutes': 0,     # 0 = detected: 1h cache writes in the transcript -> 60, else the documented default 5
    # --- Documented by Anthropic ---
    'compact_window': 0,        # 0 = detected from CLAUDE_CODE_AUTO_COMPACT_WINDOW, autoCompactWindow settings, or auto
    'context_windows': {},      # override or add models: {"id": tokens}; unknown models show no window share
    'output_prices': {},        # override or add output prices: {"id": usd} or tiers [[up_to, usd], [null, usd]]
    'prices': {},               # override or add models: {"id": [input, w5m, w1h, hit]} or tiers [[up_to, [..]], [null, [..]]]
    'price_multiplier': 1.0,    # 1.1 for US-only inference (inference_geo), see the pricing page; scales both sums
    'image_patch_px': 28,       # visual token = 28x28 px patch: https://platform.claude.com/docs/en/build-with-claude/vision
    'image_max_edge': 2576,     # high-resolution tier (Claude 4.7 and later); standard tier: 1568
    'image_max_visual_tokens': 4784,  # high-resolution tier; standard tier: 1568
    # --- Estimate where no transcript exists (Claude Projects threads). Off: nothing there is measured ---
    # Measured 14.12 on 771 local Claude Code sessions, calibrated on half, checked on the other half (docs/evidence.md)
    'estimate_without_transcript': True,  # C = calibration * (start + counted characters / chars_per_token + images)
    'chars_per_token': 2.2,     # measured: tool output 2.0–2.5 (Latin, Cyrillic), Hebrew 1.38; Anthropic publishes no ratio
    'estimate_start_tokens': 78071,  # measured median context of a session's first call
    'estimate_calibration': 1.168,   # measured: the estimate undercounts thinking, system prompt and tool definitions
    'estimate_miss_rate': 0.0142,    # measured median cache miss rate
}

STATE_DIR = os.path.join(os.path.expanduser('~'), '.claude', 'cache-cliff')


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
# File signatures (magic bytes) as they start in base64. A string is an attachment only if it starts with one.
MAGIC_B64 = {'iVBORw0KGgo': 'png', '/9j/': 'jpeg', 'R0lGODdh': 'gif', 'R0lGODlh': 'gif', 'UklGR': 'webp',
             'JVBERi0': 'pdf'}


def attachment_kind(t):
    """'png' / 'jpeg' / 'gif' / 'webp' / 'pdf' if `t` is base64 of such a file (by its signature), else None."""
    if not isinstance(t, str) or len(t) < 16: return None
    for head, kind in MAGIC_B64.items():
        if t.startswith(head):
            if kind == 'webp':
                import base64
                try: raw = base64.b64decode(t[:16])
                except ValueError: return None
                if raw[8:12] != b'WEBP': return None
            return kind
    return None


def _looks_binary(t, min_chars=0):
    return attachment_kind(t) is not None


def image_dims(b64):
    """(width, height) read from the PNG/GIF/WebP/JPEG header, or None."""
    import base64, struct
    try: raw = base64.b64decode(b64[:87384] + '=' * (-len(b64[:87384]) % 4), validate=False)
    except (ValueError, TypeError): return None
    w = h = None
    if raw[:8] == b'\x89PNG\r\n\x1a\n' and len(raw) >= 24: w, h = struct.unpack('>II', raw[16:24])
    elif raw[:6] in (b'GIF87a', b'GIF89a') and len(raw) >= 10: w, h = struct.unpack('<HH', raw[6:10])
    elif raw[:4] == b'RIFF' and raw[8:12] == b'WEBP' and len(raw) >= 30:
        f = raw[12:16]
        if f == b'VP8X': w, h = 1 + int.from_bytes(raw[24:27], 'little'), 1 + int.from_bytes(raw[27:30], 'little')
        elif f == b'VP8 ' and raw[23:26] == b'\x9d\x01\x2a':
            w, h = struct.unpack('<HH', raw[26:30]); w, h = w & 0x3FFF, h & 0x3FFF
        elif f == b'VP8L' and raw[20] == 0x2F:
            b = int.from_bytes(raw[21:25], 'little'); w, h = (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
    elif raw[:2] == b'\xff\xd8':
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF: i += 1; continue
            m, n = raw[i + 1], struct.unpack('>H', raw[i + 2:i + 4])[0]
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                h, w = struct.unpack('>HH', raw[i + 5:i + 9]); break
            i += 2 + n
    return (w, h) if w and h else None


def visual_tokens(w, h, s=DEFAULTS):
    """Anthropic's rule: one visual token per patch, ceil(w/patch) * ceil(h/patch).
    https://platform.claude.com/docs/en/build-with-claude/vision"""
    import math
    p = s.get('image_patch_px') or 28
    return math.ceil(w / p) * math.ceil(h / p)


def resized_size(w, h, s=DEFAULTS):
    """Anthropic's reference resize: the largest aspect-preserving size within the edge and visual-token limits.
    https://platform.claude.com/docs/en/build-with-claude/vision-coordinates#resize-your-image-before-uploading"""
    import math
    p, edge, cap = s.get('image_patch_px') or 28, s.get('image_max_edge') or 2576, s.get('image_max_visual_tokens') or 4784

    def fits(a, b):
        return math.ceil(a / p) * p <= edge and math.ceil(b / p) * p <= edge and visual_tokens(a, b, s) <= cap

    if fits(w, h): return w, h
    if h > w:
        rh, rw = resized_size(h, w, s)
        return rw, rh
    aspect, lo, hi = w / h, 1, w
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        if fits(mid, max(round(mid / aspect), 1)): lo = mid
        else: hi = mid
    return lo, max(round(lo / aspect), 1)


def image_tokens(b64, s=DEFAULTS):
    """Visual tokens of a base64 image after Anthropic's resize, or None if its size can't be read."""
    d = image_dims(b64)
    return visual_tokens(*resized_size(*d, s), s) if d else None


def measure_size(x, s=DEFAULTS):
    """(text characters, image tokens, attachments of unknown size) in a hook payload value.
    Text is counted in characters as sent; images in visual tokens by Anthropic's rule; other attachments
    (PDF, unreadable headers) are counted separately and never guessed."""
    if x is None: return 0, 0, 0
    if isinstance(x, str):
        k = attachment_kind(x)
        if k is None: return len(x), 0, 0
        t = image_tokens(x, s) if k != 'pdf' else None
        return (0, t, 0) if t else (0, 0, 1)
    if isinstance(x, dict):
        blobs = [v for v in x.values() if attachment_kind(v)]
        if blobs: return tuple(map(sum, zip(*(measure_size(b, s) for b in blobs))))
        if str(x.get('type', '')).lower() in BINARY_TYPES:
            inner = [measure_size(v, s) for v in x.values() if isinstance(v, (dict, list))]
            r = tuple(map(sum, zip(*inner))) if inner else (0, 0, 0)
            return r if any(r) else (0, 0, 1)
        parts = [measure_size(v, s) for v in x.values()]
        keys = sum(len(str(k)) for k in x)
        r = tuple(map(sum, zip(*parts))) if parts else (0, 0, 0)
        return r[0] + keys, r[1], r[2]
    if isinstance(x, (list, tuple)):
        return tuple(map(sum, zip(*(measure_size(v, s) for v in x)))) if x else (0, 0, 0)
    return len(str(x)), 0, 0


def size(x, s=DEFAULTS):
    """Text characters only: what the output diet compares with its thresholds."""
    return measure_size(x, s)[0]


def tally(st, m, now):
    """Add a measure_size() triple (or plain characters) to this session's counters."""
    chars, img, unsized = m if isinstance(m, tuple) else (m, 0, 0)
    st['chars'] = int(st.get('chars') or 0) + int(chars)
    if img: st['image_tokens'] = int(st.get('image_tokens') or 0) + int(img)
    if unsized: st['unsized'] = int(st.get('unsized') or 0) + int(unsized)
    st['last'] = now


PLUGIN_ID = 'cache-cliff@cache-cliff'


def _cast(v, e):
    if isinstance(v, bool): return e if isinstance(e, bool) else str(e).strip().lower() in ('1', 'true', 'yes', 'on')
    if isinstance(v, (int, float)) and not isinstance(v, bool): return type(v)(float(e))
    if isinstance(v, list): return e if isinstance(e, list) else [x.strip() for x in str(e).split(',') if x.strip()]
    return e


def load_settings_sources(env=os.environ):
    """{key: (value, source)}. Precedence: CACHE_CLIFF_* env > plugin options (/plugin configure: hook env
    CLAUDE_PLUGIN_OPTION_*, or pluginConfigs in ~/.claude/settings.json) > <project>/.claude/cache-cliff.json >
    ~/.claude/cache-cliff.json > default."""
    home = env.get('HOME') or os.path.expanduser('~')
    out = {k: (v, 'default') for k, v in DEFAULTS.items()}
    for path, label in ((os.path.join(home, '.claude', 'cache-cliff.json'), '~/.claude/cache-cliff.json'),
                        (os.path.join(env.get('CLAUDE_PROJECT_DIR', '.'), '.claude', 'cache-cliff.json'),
                         '<project>/.claude/cache-cliff.json')):
        try:
            with open(path, encoding='utf-8') as f:
                for k, v in json.load(f).items(): out[k] = (v, label)
        except (OSError, ValueError, AttributeError): pass
    try:
        with open(os.path.join(home, '.claude', 'settings.json'), encoding='utf-8') as f:
            opts = ((json.load(f).get('pluginConfigs') or {}).get(PLUGIN_ID) or {}).get('options') or {}
    except (OSError, ValueError, AttributeError): opts = {}
    for k, v in DEFAULTS.items():
        if isinstance(v, dict): continue
        for val, label in ((opts.get(k), 'plugin options'), (env.get('CLAUDE_PLUGIN_OPTION_' + k.upper()), 'plugin options'),
                           (env.get('CACHE_CLIFF_' + k.upper()), 'env CACHE_CLIFF_' + k.upper())):
            if val in (None, ''): continue
            try: out[k] = (_cast(v, val), label)
            except ValueError: pass
    return out


def load_settings(env=os.environ):
    return {k: v for k, (v, _) in load_settings_sources(env).items()}


def settings_report(env=os.environ):
    """Markdown table of every effective setting, its source, and how to change it."""
    rows = ['| Setting | Value | Source |', '|---|---|---|']
    for k, (v, src) in load_settings_sources(env).items():
        val = json.dumps(v, ensure_ascii=False)
        if len(val) > 80: val = val[:77] + '…'
        rows.append(f'| `{k}` | `{val}` | {src} |')
    return ('cache-cliff settings, highest priority first: `CACHE_CLIFF_<NAME>` environment variable; plugin options '
            '(`/plugin configure cache-cliff@cache-cliff`); `<project>/.claude/cache-cliff.json`; '
            '`~/.claude/cache-cliff.json`; default. Lists are comma-separated in env.\n\n' + '\n'.join(rows))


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


def _tiers(p):
    """Accept (in, w5, w1, hit) or [(up_to, (in, w5, w1, hit)), ...] and return the tier list."""
    if p and isinstance(p[0], (int, float)): return [(None, tuple(p))]
    return [(None if u is None else int(u), tuple(v)) for u, v in p]


def rates(model, s, prompt_tokens=0):
    """List prices of `model` for one request of `prompt_tokens` (input + cache reads + cache writes)."""
    own = s.get('prices') or {}
    p = own.get(model) or PRICES.get(model) or own.get(s['default_model']) or PRICES[s['default_model']]
    for up_to, v in _tiers(p):
        if up_to is None or prompt_tokens <= up_to: return v
    return _tiers(p)[-1][1]


def measure(calls, s):
    """C, S, miss, ttl, model from the transcript calls; miss is None until there are enough calls."""
    at, model, u = calls[-1]
    c = ctx(u)
    S = s['fresh_start_tokens'] or ctx(calls[0][2])
    read = sum(x[2].get('cache_read_input_tokens') or 0 for x in calls[1:])
    write = sum(x[2].get('cache_creation_input_tokens') or 0 for x in calls[1:])
    if s['miss_rate']: miss = s['miss_rate']
    elif len(calls) >= s['miss_rate_min_calls'] and read + write: miss = write / (read + write)
    else: miss = None
    h1 = any(((x[2].get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0) > 0 for x in calls)
    ttl = s['cache_ttl_minutes'] or (60 if h1 else 5)   # 5 min is the documented default TTL
    return c, S, miss, ttl, model.split('[')[0]


def _side(c, n, miss, ttl, first_cold, price):
    inp, w5, w1, hit = price
    w = (w1 if ttl >= 60 else w5) / inp       # documented: 5m write 1.25x input, 1h write 2x input
    r = hit / inp
    step = (1 - miss) * r + miss * w
    return c * ((w if first_cold else step) + (n - 1) * step) * inp / 1e6


def costs(c, S, H, n, miss, ttl, pause_min, price, price_fresh=None, mult=1.0):
    """USD for the next n steps: staying (context c) vs a fresh session (S + H). Each side is priced at the
    tier for its own prompt length."""
    stay = _side(c, n, miss, ttl, pause_min > ttl, price)
    fresh = _side(S + H, n, miss, ttl, True, price_fresh or price)
    return stay * mult, fresh * mult


def window(model, s):
    return (s.get('context_windows') or {}).get(model) or CONTEXT_WINDOWS.get(model) or 0


def _tokens(v):
    """'400k', '1M', 200000, 'auto' -> int or 'auto' or None."""
    if v is None or v == '': return None
    if isinstance(v, (int, float)): return int(v)
    t = str(v).strip().lower()
    if t == 'auto': return 'auto'
    try: return int(float(t[:-1]) * (1000 if t[-1] == 'k' else 1_000_000)) if t[-1] in 'km' else int(float(t))
    except ValueError: return None


def _settings_files(env):
    proj = env.get('CLAUDE_PROJECT_DIR', '.')
    for p in (os.path.join(proj, '.claude', 'settings.local.json'), os.path.join(proj, '.claude', 'settings.json'),
              os.path.join(env.get('HOME') or os.path.expanduser('~'), '.claude', 'settings.json')):
        try:
            with open(p, encoding='utf-8') as f: yield json.load(f)
        except (OSError, ValueError): continue


def compact_window(model, s, env=os.environ):
    """(tokens, source) at which Claude Code compacts this session, from what is configured:
    your compact_window setting, CLAUDE_CODE_AUTO_COMPACT_WINDOW, CLAUDE_CODE_DISABLE_1M_CONTEXT, then
    modelSettings[model].autoCompactWindow / autoCompactWindow in settings files (local, project, user),
    else the documented `auto`. A size saved only to your claude.ai account is not visible here."""
    win = window(model, s)
    cap = (lambda n: min(n, win) if win else n)
    if s.get('compact_window'): return cap(int(s['compact_window'])), 'your setting'
    files = list(_settings_files(env))
    envs = [env] + [f.get('env') or {} for f in files]
    off = any(str(e.get(k, '')).strip() in ('1', 'true') for e in envs for k in ('DISABLE_AUTO_COMPACT', 'DISABLE_COMPACT'))
    if off or any(f.get('autoCompactEnabled') is False for f in files):
        return (win, 'auto-compact off') if win else (0, '')
    for e in envs:
        v = _tokens(e.get('CLAUDE_CODE_AUTO_COMPACT_WINDOW'))
        if isinstance(v, int): return cap(v), 'CLAUDE_CODE_AUTO_COMPACT_WINDOW'
    if any(str(e.get('CLAUDE_CODE_DISABLE_1M_CONTEXT', '')).strip() in ('1', 'true') for e in envs) and win >= 1_000_000:
        return DISABLED_1M_WINDOW, 'CLAUDE_CODE_DISABLE_1M_CONTEXT'
    for f in files:
        for v in (((f.get('modelSettings') or {}).get(model) or {}).get('autoCompactWindow'), f.get('autoCompactWindow')):
            v = _tokens(v)
            if isinstance(v, int): return cap(v), 'autoCompactWindow'
            if v == 'auto': break
    if model in AUTO_COMPACT: return AUTO_COMPACT[model], 'auto'
    return (win, 'window') if win else (0, '')


def subagents(path, s, since=0):
    """Subagent runs of this session from <session>/subagents/agent-*.jsonl: [(type, usd or None, at_first)]."""
    d = path[:-len('.jsonl')] + os.sep + 'subagents' if path.endswith('.jsonl') else ''
    runs = []
    for f in sorted(glob.glob(os.path.join(d, 'agent-*.jsonl'))) if d else []:
        try:
            with open(f[:-len('.jsonl')] + '.meta.json', encoding='utf-8') as m: kind = json.load(m).get('agentType') or '?'
        except (OSError, ValueError): kind = '?'
        calls = all_calls(f, sidechains=True)
        if not calls: continue
        usd = [call_cost(mo, u, s) for _, mo, u in calls]
        runs.append((kind, None if None in usd else sum(usd), calls[0][0],
                     sum(x for (at, _, _), x in zip(calls, usd) if x is not None and at >= since)))
    return runs


def cache_state(pause, ttl):
    """'expired' after an idle break longer than the TTL, else whole minutes of the TTL left."""
    return 'expired' if pause > ttl else f'warm, {int(ttl - pause)} of {ttl} min left'


def advice(where, s=None):
    s = s or DEFAULTS
    t = s.get('advice_project' if where == 'project' else 'advice_cli') or DEFAULTS['advice_project' if where == 'project' else 'advice_cli']
    return t


def handoff_prompt(s):
    t = s.get('handoff_prompt') or DEFAULTS['handoff_prompt']
    try: return t.format(handoff_tokens=s['handoff_tokens'], work_dir=s.get('work_dir') or '.claude/cache-cliff/work')
    except (KeyError, IndexError, ValueError): return t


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
        if miss is None:
            return None, f'{where} measured C={c} waiting for {s["miss_rate_min_calls"]} calls to measure miss (have {len(calls)})'
    else:   # no transcript: only with your explicit estimate settings
        if not s.get('estimate_without_transcript'): return None, f'{where} no transcript; estimate off'
        if not s.get('chars_per_token'): return None, f'{where} no transcript; estimate needs chars_per_token'
        if not st.get('chars') and not st.get('image_tokens'): return None, f'{where} no transcript, nothing counted yet'
        S = s['fresh_start_tokens'] or s['estimate_start_tokens']
        k = s.get('estimate_calibration') or 1.0
        c = int(k * (S + st.get('chars', 0) / s['chars_per_token'] + st.get('image_tokens', 0)))
        miss = s['miss_rate'] or s['estimate_miss_rate']
        ttl = s['cache_ttl_minutes'] or 5
        model = s['default_model']
        last, est = st.get('prev_last'), True
    pause = (now - (last or now)) / 60
    H = s['handoff_tokens']
    stay, fresh = costs(c, S, H, s['steps_ahead'], miss, ttl, pause, rates(model, s, c), rates(model, s, S + H),
                        s.get('price_multiplier') or 1.0)
    hinted = st.get('hinted_c')
    if hinted is not None and c < hinted * s['reset_ratio']: hinted = None      # compacted or cleared since
    go = c >= s['min_context_tokens'] and stay > fresh and (hinted is None or c >= hinted + s['remind_every_tokens'])
    line = (f'{where} {"est" if est else "measured"} C={c} S={S} miss={miss:.3f} ttl={ttl} pause={pause:.0f}m '
            f'model={model} stay=${stay:.4f} fresh=${fresh:.4f} unsized={st.get("unsized", 0)} hint={int(go)}')
    if not go: return None, line
    st['hinted_c'], st['hinted_at'], st['hint_cold'] = c, now, pause > ttl
    cold = f'The cache expired ({int(pause)} min idle, TTL {ttl} min), so this turn re-writes it. ' if pause > ttl else ''
    cw, src = compact_window(model, s, env)
    share = f', {c / cw:.1%} of the {cw:,} tokens where Claude Code compacts ({src})' if cw else ''
    warm = '' if pause > ttl else f' Cache {cache_state(pause, ttl)}.'
    if est:
        how = (f'ESTIMATE, no transcript here: {s.get("estimate_calibration") or 1.0} × ({S:,} start tokens + counted '
               f'characters / {s["chars_per_token"]} + {st.get("image_tokens", 0):,} image tokens); measured error: '
               f'median 7.5%, p90 21%')
        if st.get('unsized'): how += f'; {st["unsized"]} attachment(s) of unknown size not included'
    else:
        how = f'measured from this session, cache miss {miss:.1%}'
    msg = (f'🧗 cache-cliff: {cold}Each step re-reads {c:,} tokens ({how}{share}).{warm} '
           f'Your next {s["steps_ahead"]} steps (setting steps_ahead) cost ${stay:.2f} here vs ${fresh:.2f} '
           f'in a fresh session of {S:,} + {H:,} handoff tokens (Anthropic list prices, {model}). ' + advice(where, s))
    return msg, line


DIET_RULE = ('Keep this session cheap: every token in the context is re-read on every step. When an answer or a '
             'command output would be longer than {long} characters, write it to a file and put only a short summary '
             'and the file path in the chat. For long command output, redirect it to a file and read only the lines '
             'you need with {search}. Read a document in full only when its exact content matters.')


WORKER_NOTE = (' For a self-contained task with a long result, you can delegate it to the cache-cliff:clean-worker '
               'agent: give it the whole task and the work folder {work}; it returns only a file path and a short summary.')


def diet_rule(s):
    t = s.get('diet_rule') or DIET_RULE
    try: rule = t.format(long=s['long_output_chars'], search=s['search_tool'])
    except (KeyError, IndexError, ValueError): rule = t
    if s.get('diet_rule') or not s.get('work_dir'): return rule     # your own rule replaces everything
    return rule + WORKER_NOTE.format(work=s['work_dir'])


def diet_nudge(ev, st, s, chars):
    """One-line nudge after a big tool result, rate-limited by diet_remind_chars."""
    if not s.get('output_diet') or ev.get('tool_name') in (s.get('diet_ignore_tools') or []): return None
    if chars < s['big_tool_output_chars']: return None
    last = st.get('nudged_at_chars')
    if last is not None and st.get('chars', 0) - last < s['diet_remind_chars']: return None
    st['nudged_at_chars'] = st.get('chars', 0)
    return (f'cache-cliff: that {ev.get("tool_name") or "tool"} result was {chars:,} characters and is now '
            f're-read on every step. Next time write long output to a file and read only what you need with '
            f'{s["search_tool"]}; keep chat replies under {s["long_output_chars"]} characters with a file link for the rest.')


BLOCK_TAIL = ' Your message was not sent (setting on_hint=block). Send it again to continue in this session.'


def prompt_hash(p):
    return hashlib.sha256(str(p or '').strip().encode('utf-8', 'ignore')).hexdigest()[:16]


def should_block(s, st):
    """Block only when asked to; with block_on=cache_expired, only when this hint found the cache expired."""
    if s.get('on_hint') != 'block': return False
    if s.get('block_on') == 'cache_expired': return bool(st.get('hint_cold'))
    return True


def trim_output(ev, st, s, sid):
    """Bash result above big_tool_output_chars: save it whole to a file and return the shortened output Claude
    should see instead (PostToolUse updatedToolOutput), or None."""
    r = ev.get('tool_response')
    if not s.get('trim_big_output') or ev.get('tool_name') != 'Bash' or not isinstance(r, dict): return None
    out, err = r.get('stdout'), r.get('stderr') or ''
    if not isinstance(out, str) or not isinstance(err, str) or r.get('isImage'): return None
    if r.get('persistedOutputPath'): return None    # Claude Code already saved it whole and shows a short preview
    n = len(out) + len(err)
    if n <= s['big_tool_output_chars']: return None
    d = os.path.expanduser(s.get('output_dir') or os.path.join(STATE_DIR, 'out'))
    os.makedirs(d, exist_ok=True)
    st['trimmed'] = st.get('trimmed', 0) + 1
    safe = ''.join(ch for ch in str(sid) if ch.isalnum() or ch in '-_')[:64] or 'session'
    path = os.path.join(d, f'{safe}-{st["trimmed"]}.txt')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(out + ('\n--- stderr ---\n' + err if err else ''))
    half = max(0, s['long_output_chars'] // 2)

    def cut(t, keep):
        if len(t) <= 2 * keep: return t
        return (t[:keep] + f'\n[cache-cliff: {len(t) - 2 * keep:,} of {len(t):,} characters omitted. '
                f'Full output: {path}. Read only the lines you need with {s["search_tool"]}.]\n' + t[-keep:])
    return dict(r, stdout=cut(out, half), stderr=cut(err, half))


def call_cost(model, u, s):
    """USD of one model call from its own usage fields at list prices, or None for a model without prices."""
    own, outs = s.get('prices') or {}, s.get('output_prices') or {}
    if model not in own and model not in PRICES: return None
    o = outs.get(model, OUTPUT_PRICES.get(model))
    if o is None: return None
    n = ctx(u)
    inp, w5, w1, hit = rates(model, s, n)
    if not isinstance(o, (int, float)):
        o = next((v for up, v in o if up is None or n <= up), o[-1][1])
    cr = u.get('cache_creation') or {}
    e5, e1 = cr.get('ephemeral_5m_input_tokens'), cr.get('ephemeral_1h_input_tokens')
    if e5 is None and e1 is None: e5, e1 = u.get('cache_creation_input_tokens') or 0, 0
    usd = ((u.get('input_tokens') or 0) * inp + (e5 or 0) * w5 + (e1 or 0) * w1
           + (u.get('cache_read_input_tokens') or 0) * hit + (u.get('output_tokens') or 0) * o) / 1e6
    return usd * (s.get('price_multiplier') or 1.0)


def all_calls(path, sidechains=False):
    """Every main-conversation model call in the transcript, compactions included: [(epoch, model, usage)]."""
    out, seen = [], {}
    with open(path, encoding='utf-8', errors='ignore') as f:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            m = d.get('message') or {}
            if (d.get('isSidechain') and not sidechains) or d.get('type') != 'assistant' or not isinstance(m, dict) or not m.get('usage'): continue
            at = _ts(d.get('timestamp'))
            if at is None: continue
            k = m.get('id') or d.get('uuid')
            row = (at, (m.get('model') or '').split('[')[0], m['usage'])
            if k in seen: out[seen[k]] = row
            else: seen[k] = len(out); out.append(row)
    return out


def money(x):
    return f'${x:,.2f}' if x >= 0.01 else f'${x:,.4f}'


def stats_line(ev, s, st, now=None, env=os.environ):
    """One line after each reply: context vs the compaction point and window, cache expiry time, this turn's and
    the session's cost at list prices (subagents included), and the two sums for the next steps."""
    now = now or time.time()
    path = ev.get('transcript_path') or ''
    if not s.get('stats_line') or not path or not os.path.exists(path): return None
    calls, last = read_usage(path)
    if not calls: return None
    c, S, miss, ttl, model = measure(calls, s)
    every = all_calls(path)
    costs_ = [call_cost(m, u, s) for _, m, u in every]
    turn_at = st.get('turn_at') or 0
    runs = subagents(path, s, since=turn_at)
    unpriced = sum(1 for x in costs_ if x is None) + sum(1 for r in runs if r[1] is None)
    win = window(model, s)
    cw, src = compact_window(model, s, env)
    head = f'🧗 {c:,} tokens'
    if src == 'auto-compact off': head += f' · window {cw:,}, {c / cw:.0%} used (auto-compact off)'
    elif cw: head += f' · compacts at {cw:,}' + (f' ({src})' if src != 'window' else '') + f', {c / cw:.0%} used'
    if win and win != cw: head += f' · window {win:,}'
    parts = [head]
    until = time.strftime('%H:%M', time.localtime((last or now) + ttl * 60))
    parts.append(f'cache warm until {until}' if (now - (last or now)) / 60 <= ttl else 'cache expired')
    turn = sum(x for (at, _, _), x in zip(every, costs_) if at >= turn_at and x is not None) + sum(r[3] for r in runs)
    parts.append(f'this turn {money(turn)}')
    total = sum(x for x in costs_ if x is not None) + sum(r[1] for r in runs if r[1] is not None)
    parts.append(f'session {money(total)}' + (f' (+{unpriced} without a list price)' if unpriced else ''))
    if runs:
        kinds = {}
        for r in runs: kinds[r[0]] = kinds.get(r[0], 0) + 1
        what = ', '.join(f'{n} {k}' for k, n in sorted(kinds.items(), key=lambda x: -x[1]))
        parts.append(f'subagents {len(runs)} ({what}) {money(sum(r[1] for r in runs if r[1] is not None))}')
    if miss is not None:
        stay, fresh = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, 0, rates(model, s, c),
                            rates(model, s, S + s['handoff_tokens']), s.get('price_multiplier') or 1.0)
        parts.append(f'next {s["steps_ahead"]}: {money(stay)} here / {money(fresh)} fresh')
    return ' · '.join(parts)


def statusline(ev, s):
    """One line for Claude Code's status line: context vs window, cache state, and the two sums."""
    path = ev.get('transcript_path') or ''
    calls, last = (read_usage(path) if path and os.path.exists(path) else ([], None))
    if not calls: return '🧗 cache-cliff: waiting for the first model call'
    c, S, miss, ttl, model = measure(calls, s)
    win = (ev.get('context_window') or {}).get('context_window_size') or window(model, s)
    cw, src = compact_window(model, s)
    pause = (time.time() - (last or time.time())) / 60
    line = f'🧗 {c:,}' + (f' / {cw:,} until compaction ({c / cw:.0%})' if cw else '') \
        + (f' · window {win:,}' if win and win != cw else '') + f' · cache {cache_state(pause, ttl)}'
    if miss is None: return line + f' · measuring ({len(calls)}/{s["miss_rate_min_calls"]} calls)'
    stay, fresh = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, pause, rates(model, s, c),
                        rates(model, s, S + s['handoff_tokens']), s.get('price_multiplier') or 1.0)
    return line + f' · next {s["steps_ahead"]}: ${stay:.2f} here, ${fresh:.2f} fresh'


def main():
    try:
        mode = sys.argv[1] if len(sys.argv) > 1 else 'prompt'
        if mode == 'handoff-prompt':            # for the /cache-cliff:handoff skill; no stdin
            print(handoff_prompt(load_settings()))
            return
        if mode == 'settings':                  # for the /cache-cliff:settings skill; no stdin
            print(settings_report())
            return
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
        if mode == 'statusline':                # Claude Code status line: read-only, prints one line
            print(statusline(ev, load_settings()))
            return
        if mode == 'tool':
            s = load_settings()
            trimmed = trim_output(ev, st, s, sid)
            if trimmed is not None:                 # Claude sees the shortened output; count what it sees
                ev = dict(ev, tool_response=trimmed)
            m_in, m_out = measure_size(ev.get('tool_input'), s), measure_size(ev.get('tool_response'), s)
            tally(st, tuple(a + b for a, b in zip(m_in, m_out)), now)
            nudge = None if trimmed is not None else diet_nudge(ev, st, s, m_out[0])   # text only, never images
            save_state(sid, st)
            if trimmed is not None:
                print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse',
                                                         'updatedToolOutput': trimmed}}, ensure_ascii=False))
                return
            if nudge:
                print(json.dumps({'hookSpecificOutput': {'hookEventName': 'PostToolUse',
                                                         'additionalContext': nudge}}, ensure_ascii=False))
            return
        if mode == 'stop':
            s = load_settings()
            tally(st, measure_size(ev.get('last_assistant_message'), s), now)
            save_state(sid, st)
            line = stats_line(ev, s, st, now)
            if line: print(json.dumps({'systemMessage': line}, ensure_ascii=False))
            return
        s = load_settings()
        st['prev_last'] = st.get('last')
        st['turn_at'] = now                     # this turn's calls are the ones after this moment
        tally(st, measure_size(ev.get('prompt'), s), now)
        ph = prompt_hash(ev.get('prompt'))
        resent = st.pop('blocked_hash', None) == ph     # the message we stopped, sent again: let it through
        msg, line = decide(ev, s, now=now, state=st)
        block = bool(msg) and not resent and should_block(s, st)
        if block: st['blocked_hash'] = ph
        save_state(sid, st)
        if s.get('log_file'):
            try:
                with open(os.path.expanduser(s['log_file']), 'a', encoding='utf-8') as f:
                    f.write(time.strftime('%Y-%m-%dT%H:%M:%SZ ', time.gmtime()) + line + '\n')
            except OSError: pass
        if not msg: return
        if block:
            print(json.dumps({'decision': 'block', 'reason': msg + BLOCK_TAIL}, ensure_ascii=False))
            return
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
