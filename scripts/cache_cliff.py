#!/usr/bin/env python3
"""cache-cliff: tells you when your long Claude Code session costs more than starting fresh.

Every turn Claude Code re-reads the whole conversation. The prompt cache makes that cheap, but not free:
a cache hit still costs 2.5-10% of input (pricing page), a part of the context is re-written on every step, and after the
cache TTL expires (5 min or 1 h) the next step re-writes *everything* at 1.25-2x the input price.
This hook runs on every prompt (UserPromptSubmit), reads the session transcript, and compares:

  stay  = sum over k<N of step(C + k*D)     C = context the session re-reads now
  fresh = handoff turn + (S+H+D) * w + sum over 0<k<N of step(S+H + k*D)
  step(x) = x * r + D * w                   D = tokens written per warm step (new content), the same on both
                                            sides; r = cache-hit price, w = cache-write price (both / input price)
  first step of stay = (C+D) * w if the cache has expired; handoff turn = C * (w if expired, else r) + H output,
  paid in the old session before the fresh one starts.

When a fresh session is at least `min_saving_pct` cheaper over the next N steps, it shows one hint (to you, to
the model, or both). Pure Python, no dependencies, no network; it never blocks a prompt.
Settings: see DEFAULTS and README.md.

Where there is no usable transcript (Claude Projects threads), the hint is an ESTIMATE from counted characters
with measured defaults (`estimate_without_transcript`, on by default). In Projects there is no /clear or /compact, so the hint
says to continue in a new thread instead. Images count by Anthropic's documented 28x28 px patch rule.

Output diet (optional, on by default): at session start Claude gets a short rule — long answers and long
command output go to a file, the chat gets a summary and the path; after a tool returns more than
`big_tool_output_chars`, Claude gets a one-line nudge. All thresholds and texts are settings.

Modes (argv[1]): prompt (default, UserPromptSubmit), tool (PostToolUse), stop (Stop), start (SessionStart),
compacted (PostCompact), worker-start (SubagentStart), worker-stop (SubagentStop), agent, worker-bash and handback
(PreToolUse), statusline, settings, gain, schema, handoff-prompt; reset is an alias of start kept for old hook files.
"""
import bisect, datetime, glob, json, os, re, shlex, sqlite3, sys, time

# Anthropic list prices, USD per million tokens: (input, 5m cache write, 1h cache write, cache hit).
# Source: https://platform.claude.com/docs/en/about-claude/pricing (checked 2026-12-14).
# A model may have tiers by prompt length (input + cache reads + cache writes of one request):
# [(up_to_tokens, prices), ..., (None, prices)]. Unknown models use `default_model`.
PRICES = {
    'claude-fable-5-2':  [(None, (8.00, 10.00, 16.00, 0.20))],
    'claude-fable-5-1':  [(None, (10.00, 12.50, 20.00, 0.25))],
    'claude-fable-5':    [(None, (10.00, 12.50, 20.00, 1.00))],
    'claude-opus-5-5':   [(None, (4.00, 5.00, 8.00, 0.20))],
    'claude-opus-5':     [(None, (5.00, 6.25, 10.00, 0.50))],
    'claude-opus-4-8':   [(None, (5.00, 6.25, 10.00, 0.50))],
    'claude-opus-4-7':   [(None, (5.00, 6.25, 10.00, 0.50))],
    'claude-opus-4-6':   [(None, (5.00, 6.25, 10.00, 0.50))],
    'claude-sonnet-5-5': [(None, (2.00, 2.50, 4.00, 0.10))],
    'claude-sonnet-5':   [(None, (2.00, 2.50, 4.00, 0.20))],
    'claude-sonnet-4-6': [(None, (3.00, 3.75, 6.00, 0.30))],
    'claude-haiku-5-5':  [(100_000, (0.10, 0.125, 0.20, 0.01)), (None, (0.50, 0.625, 1.00, 0.05))],
}

# Output prices, USD per million tokens, same source and date; Haiku 5.5 by prompt-length tier.
OUTPUT_PRICES = {'claude-fable-5-2': 40.00, 'claude-fable-5-1': 50.00, 'claude-opus-5-5': 20.00,
                 'claude-sonnet-5-5': 10.00, 'claude-haiku-5-5': [(100_000, 0.50), (None, 2.50)],
                 'claude-fable-5': 50.00, 'claude-opus-5': 25.00, 'claude-opus-4-8': 25.00, 'claude-opus-4-7': 25.00,
                 'claude-opus-4-6': 25.00, 'claude-sonnet-5': 10.00, 'claude-sonnet-4-6': 15.00}

# Context window in tokens. Source: https://platform.claude.com/docs/en/about-claude/models/overview (checked 2026-12-14).
CONTEXT_WINDOWS = {'claude-fable-5-2': 1_000_000, 'claude-fable-5-1': 1_000_000, 'claude-opus-5-5': 1_000_000,
                   'claude-sonnet-5-5': 1_000_000, 'claude-haiku-5-5': 1_000_000,
                   'claude-fable-5': 1_000_000, 'claude-opus-5': 1_000_000, 'claude-opus-4-8': 1_000_000,
                   'claude-opus-4-7': 1_000_000, 'claude-sonnet-5': 1_000_000}
# Opus 4.6 and Sonnet 4.6 are left out: in Claude Code they run at 200K unless the [1m] variant is chosen, and the
# transcript's model id does not show which.

# Claude Code compacts before the window: on current models with a native 1M window the default `auto` is 400K.
# Source: https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model (checked 2026-12-14).
AUTO_COMPACT = {m: 400_000 for m in CONTEXT_WINDOWS}
PCT_SOURCE = '{pct:g}% override'  # compaction-point source shown in the hint and the stats line
COMPACT_OUTPUT_RESERVE = 20_000  # window minus this = effective window (measured, see compact_window)
DISABLED_1M_WINDOW = 200_000   # CLAUDE_CODE_DISABLE_1M_CONTEXT=1: "compact at the 200K boundary" (same page)

# Every default is either documented by Anthropic (doc link), measured from your own session, or your choice.
DEFAULTS = {
    # --- Your choices: what "worth moving" and "long" mean to you ---
    'steps_ahead': 10,          # N: how many more steps you expect in this task
    'handoff_tokens': 4000,     # H: size of the note you carry into the fresh session
    'remind_every_tokens': 50000,  # hint again only after the context grew this much since the last hint
    'min_context_tokens': 30000,   # never hint below this
    'min_saving_pct': 20,       # hint only when the fresh session is at least this % cheaper over steps_ahead; 0 = any saving
    'reset_ratio': 0.5,         # context fell below this share of the last hint -> it was compacted, hint anew
    'miss_rate_min_calls': 10,  # measure the miss rate only after this many model calls; no hint before
    'show_to': 'auto',          # 'user' (systemMessage), 'model' (additionalContext), 'both'; auto = both, model in Projects
    'surface': 'auto',          # 'cli' (/clear, /compact) or 'project' (new thread only); auto = detect
    'default_model': 'claude-opus-5-5',  # prices used when the transcript names no known model
    'output_diet': True,        # session-start rule + nudge after big tool output
    'long_output_chars': 3000,  # "long": answers or output above this go to a file, the chat gets a summary + path
    'big_tool_output_chars': 10000,  # nudge after a single tool result above this many characters
    'diet_remind_chars': 100000,     # nudge again only after this many more characters came from tools
    'search_tool': 'the Grep tool (ripgrep) or rg',  # what the rule recommends for reading only the needed lines
    'echo_tools': ['Write', 'Edit', 'MultiEdit', 'NotebookEdit'],  # their hook output echoes the file; Claude sees a short confirmation, so it is not counted or nudged
    'diet_ignore_tools': [],    # tool names never nudged, e.g. ["Read"]
    'trim_big_output': True,    # Bash only: a result above trim_min_chars goes to a file; Claude sees its first and
                                # last long_output_chars/2 characters, error-like middle lines and the file path
    'output_dir': '',           # where trimmed output is saved; '' = <state_dir>/out
    'work_dir': '.claude/cache-cliff/work',  # where the clean-worker agent saves results; relative = under the project
    'stats_line': True,         # after each reply: one line with context, cache, this turn's and the session's cost
    'stats_style': 'auto',      # 'full', or 'short' (Est. 92K/384K (24%) · cache till 13:35 · 10 steps $0.01 · new $0.02); auto = short in Projects
    'stats_in_reply': 'auto',   # 'on': also hand Claude the stats line at each prompt to end its reply with (for surfaces
                                # that do not show hook messages); 'off': never; auto = on in Projects
    'stats_in_reply_text': ('cache-cliff: add this line, verbatim, on a line of its own, once per turn: at the end of '
                            'your last message to the person in this turn only, not in earlier ones; after it leave an '
                            'empty line and then a line with --- (a horizontal rule). Put it in a plain text message '
                            '(post_message in Projects), never in the text of a widget, card or question block: that '
                            'text is only a preview and the person does not see it (setting stats_in_reply): {line}'),
    'stats_in_reply_update_text': ('cache-cliff: use this updated stats line instead of the earlier one, with the same '
                                   'rules (setting stats_in_reply): {line}'),   # after an agent or a cut output this turn
    'advice_cli': ('If the task is long: finish the current action, write a short handoff (done / left / key files), '
                   'then /clear and paste it — or /compact. The /cache-cliff:handoff command writes it for you. '
                   'Short task left? Just finish here.'),
    'advice_project': ('If the task is long: finish the current action, write a short handoff (done / left / key files) '
                       'and continue in a new thread with it. Short task left? Just finish here.'),
    'project_handoff': 'self',  # Projects: 'self' = Claude moves the work to a new thread by itself (advice_project_self);
                                # 'advise' = it only advises (advice_project) and you decide
    'advice_project_self': ('If the task is long: without asking, finish the current action, write the handoff '
                            'with /cache-cliff:handoff, ask the project\'s coordinator to start a new thread "<this '
                            'title>, part N" with the handoff path and the person\'s latest messages, tell the person in '
                            'one line with a link to the new thread, then resolve this thread with a line "Closed: '
                            'handed off to <new thread>". PR subscriptions and pending questions move with it. Fewer '
                            'steps left? Just finish here (setting project_handoff).'),
    'handoff_prompt': ('Write a handoff so a fresh session can continue this task without this conversation. Keep it under '
                       '{handoff_tokens} tokens (setting handoff_tokens). Sections: Goal; Done; Left, in order; Key files, '
                       'commands and links; Decisions and constraints; Open questions. Facts only, no history. cache-cliff created '
                       '{handoff_file} with the required frontmatter and headers: fill it in with the Edit tool, keep '
                       'every header exactly and in order, replace every "<fill in" placeholder, write "none" where '
                       'there is nothing. cache-cliff checks the file after each edit and tells you what to fix{latest}. '
                       'Then reply with exactly two lines and nothing else: line 1 is the bare path {handoff_file} '
                       '(no other words, no backticks), line 2 is the Next step line. cache-cliff checks the reply.'),
    'handoff_template': '',     # '' = templates/handoff.md of the plugin: frontmatter keys and # headers, in order
    'handoff_file': 'handoff-{date}-{time}-{session8}.md',  # in work_dir; never overwritten: -2, -3 are added
    'handoff_latest_text': '; once it is valid, cache-cliff copies it to {path}',
    'handoff_latest': 'handoff-latest.md',   # also save a copy under this name in work_dir; '' = no copy
    'log_file': '',             # optional path: one line per run (C, pause, sums, decision)
    # --- Strict files written by Claude: the plugin creates them from a template and checks them ---
    'handoff_required': ['Goal', 'Next step'],   # sections that may not be "none"
    'handoff_numbered': ['Left'],                # sections that must be a numbered list (or none)
    'handoff_code': ['Commands'],                # sections that must hold ``` code blocks (or none)
    'handoff_one_line': ['Next step'],           # sections of exactly one line
    'worker_template': '',      # '' = templates/worker-result.md of the plugin
    'worker_file': 'result-{date}-{time}-{agent8}.md',   # in work_dir; never overwritten: -2, -3 are added
    'worker_required': ['Task', 'Result'],
    'worker_reply_max_lines': 5,     # clean-worker reply: "File: <path>", then at most this many summary lines
    'worker_reply_max_chars': 600,   # ... and at most this many summary characters
    'validate_retries': 3,      # how many times Claude is sent back to fix a file or reply; then you are told
    'worker_start_text': ('cache-cliff: write your full result into {path}. It already has the required frontmatter '
                          'and headers: keep them exactly and in order, and replace every "<fill in" placeholder (write '
                          '"none" where there is nothing). Then reply with exactly "File: {path}" on the first line and at '
                          'most {lines} summary lines ({chars} characters).'),
    'invalid_file_text': 'cache-cliff: {path} does not match the {kind} format ({template}). Fix: {problems}',
    'invalid_reply_text': 'cache-cliff: your reply does not match the clean-worker format. Fix: {problems}',
    'invalid_handoff_reply_text': 'cache-cliff: your reply does not match the handoff format. Fix: {problems}',
    'gave_up_text': 'cache-cliff: {what} is still not in the required format after {n} attempts: {problems}',
    'format_error_text': 'cache-cliff: the {what} was not shown because it is malformed: {problem}. Check the setting {setting}.',
    'config_error_text': 'cache-cliff: settings ignored: {errors}',
    'state_dir': '',            # per-session state and trimmed output; '' = ~/.claude/cache-cliff
    # --- Every text you see. {name} fields are filled in; see docs/formats.md ---
    'hint_text': ('🧗 cache-cliff: {cold}Each step re-reads {tokens} tokens ({how}{share}).{warm} Your next {steps} '
                  'steps{after} (setting steps_ahead) cost {stay} here vs {fresh} in a fresh session of {start} + {handoff} '
                  'handoff tokens{handoff_turn} (Anthropic list prices, {model}). {advice}'),
    'hint_after_text': ' after this one',          # this turn runs here anyway
    'hint_handoff_turn_text': ', writing the handoff here included',
    'hint_payoff_text': 'A fresh session pays off after {n} {steps}; if fewer steps are left, staying here is cheaper. ',
    'hint_payoff_now_text': 'A fresh session is cheaper from the next step. ',  # when it pays off after 1 step
    'hint_cold_text': 'The cache expired ({idle} min idle, TTL {ttl} min), so this turn re-writes it. ',
    'hint_warm_text': ' Cache {cache}.',
    'hint_share_text': ', {pct} of {compact} tokens; Claude Code compacts at or before that point ({source})',
    'hint_measured_text': 'measured from this session, cache miss {miss}',
    'hint_estimate_text': ('ESTIMATE, no transcript here: {calibration} × ({start} start tokens + counted characters / '
                           '{chars_per_token} + {images} image tokens); measured error: {error}'),
    'hint_unsized_text': '; {n} attachment(s) of unknown size not included',
    'estimate_error': 'median 7.5%, p90 21%',   # measured, docs/evidence.md; update if you recalibrate
    'cache_warm_text': 'warm, {left} of {ttl} min left',
    'cache_expired_text': 'expired',
    'diet_rule': ('Keep this session cheap: every token in the context is re-read on every step. When an answer or a '
                  'command output would be longer than {long} characters, write it to a file and put only a short '
                  'summary and the file path in the chat. For long command output, redirect it to a file and read only '
                  'the lines you need with {search}. Read a document in full only when its exact content matters.'),
    'worker_note': (' For a self-contained task with a long result, you can delegate it to the cache-cliff:clean-worker '
                    'agent: give it the whole task and the work folder {work}; it returns only a file path and a short '
                    'summary.'),   # '' = do not mention the agent
    'worker_model_rule': (' Choose its model by difficulty with the Agent tool\'s model parameter: haiku to find, extract, '
                          'reformat or count; sonnet for research, reviews, analysis and ordinary code; opus for '
                          'architecture, hard reasoning and disputed decisions. cache-cliff keeps the choice between {min} and {max} and uses '
                          '{default} when you name none.'),   # '' = no rule; the range below still applies
    'worker_model_text': ('cache-cliff: call cache-cliff:clean-worker again with model "{used}" (you asked for '
                          '"{asked}"; allowed {min} to {max}, default {default}; settings worker_model_*).'),
    'worker_bash': False,       # let cache-cliff:clean-worker run Bash; even then commands that send data out are denied
    'worker_bash_text': ('cache-cliff: Bash is off for cache-cliff:clean-worker (setting worker_bash). Use your other '
                         'tools instead: Read, Write and Edit, and Grep and Glob where you have them.'),
    'worker_net_text': ('cache-cliff: cache-cliff:clean-worker may not send data out of this machine: {why}. Only '
                        'read-only commands are allowed (setting worker_bash).'),
    'worker_rules_file': '',    # text file with rules added to every clean-worker task; '' = none
    'worker_rules_max_chars': 4000,   # longer rules files are cut here
    'worker_rules_text': ' Rules for this task (from {path}):\n{rules}',
    'worker_rules_cut_text': '\n(cut at {n} characters, setting worker_rules_max_chars)',
    'worker_rules_missing_text': ' cache-cliff: the rules file {path} could not be read ({error}); setting worker_rules_file.',
    'worker_model_default': 'sonnet',   # clean-worker model when the caller names none; 'caller' or '' = the caller's model
    'worker_model_min': 'haiku',        # cheapest model clean-worker may run on
    'worker_model_max': 'opus',         # most expensive model clean-worker may run on; 'fable' allows Fable
    'worker_effort': 'medium',          # clean-worker effort; medium = the Claude Code default of current models
    'worker_effort_rule': ' Call it with effort "{effort}" (setting worker_effort).',   # added only when not medium
    'worker_effort_text': ('cache-cliff: call cache-cliff:clean-worker again with effort "{wanted}" (you asked for '
                           '"{asked}"; setting worker_effort).'),
    'nudge_text': ('cache-cliff: that {tool} result was {chars} characters and is now re-read on every step. Next time '
                   'write long output to a file and read only what you need with {search}; keep chat replies under '
                   '{long} characters with a file link for the rest.'),
    'trim_keep_chars': 0,       # characters kept at the start and at the end of each stream; 0 = long_output_chars / 2
    'trim_min_chars': 4000,     # trim a Bash result above this many characters (stdout + stderr); 0 = big_tool_output_chars
    'trim_skip_commands': ['cat', 'head', 'tail', 'sed', 'nl', 'less', 'more', 'bat'],  # a command whose last part
                                # starts with one of these reads a file on purpose: its output is never trimmed
    'trim_signal_lines': 40,    # up to this many middle lines that match trim_signal_pattern stay visible; 0 = none
    'trim_signal_pattern': (r'error|fail|exception|traceback|panic|fatal|denied|not found|no such|warn|assert|'
                            r'cannot|can\'t|unable|refused|timed? ?out|exit code|segfault|✗|✘'),
    'trim_signal_header': '[cache-cliff: lines from the omitted part that look like errors or warnings, by line number:]',
    'trim_collapse_min': 3,     # a run of at least this many lines that differ only in digits shows as one line
                                # + "(xN similar lines)"; 0 = off
    'trim_marker': ('[cache-cliff: {omitted} of {total} characters omitted. Full output: {path}. Read only the lines '
                    'you need with {search}.]'),
    'stats_parts': ['context', 'compacted', 'cache', 'turn', 'session', 'subagents', 'next', 'agents', 'files'],   # order; drop any you do not want
    'compacted_label_turns': 3,  # your messages after a compaction that show its time in the stats line; 0 = never
    'stats_separator': ' · ',
    'stats_texts': {             # stats line and status line pieces; set only the keys you change
        'prefix': '🧗 ',
        'context': '{tokens} tokens',
        'estimate': 'ESTIMATE (no transcript) ',
        'compacts': ' · compacts at {compact}{source}, {pct} used',
        'compacts_source': ' ({source})',
        'compact_off': ' · window {compact}, {pct} used (auto-compact off)',
        'window': ' · window {window}',
        'cache_warm': 'cache warm until {until}',
        'cache_expired': 'cache expired',
        'cache_ttl': 'cache lives {ttl} min, then re-written',
        'cache_from': 'cache warm until {until} or later',
        'turn': 'this turn {usd}',
        'session': 'session {usd}',
        'unpriced': ' (+{n} without a list price)',
        'subagents': 'subagents {n} ({kinds}) {usd}',
        'agents': 'agents this session: {models}{turn}',   # Agent calls of the session by model, e.g. "1 haiku, 2 sonnet"
        'files': '{n} tool outputs saved to a file this session{turn}',   # cut by trim_big_output or saved by Claude Code
        'turn_count': ' (+{n} this turn)',  # {turn} in agents / files when this turn added some
        'next': 'next {steps}: {stay} here / {fresh} fresh',
        'price_pending': 'cost after the first reply',
        'compacted': 'compacted',          # {time} = when, if you want it
        'short_context': '{est}{tokens}K/{compact}K ({pct})',
        'short_estimate': 'Est. ',
        'short_cache_warm': 'cache till {until}',
        'short_cache_expired': 'cache expired',
        'short_cache_ttl': 'cache {ttl} min, then cold',
        'short_cache_from': 'cache ≥ {until}',
        'short_agents': '{models}{turn}',
        'short_files': '{n} {files}{turn}',   # {files} = file or files
        'short_turn_count': ' (+{n})',
        'short_next': '{steps} steps {stay} · new {fresh}',
        'short_pending': 'cost after 1st reply',
        'short_compacted': 'compacted',
        'status_context': '{tokens}',
        'status_compacts': ' / {compact} until compaction ({pct})',
        'status_cache': 'cache {cache}',
        'status_next': ' · next {steps}: {stay} here, {fresh} fresh',
        'status_measuring': ' · measuring ({have}/{need} calls)',
        'status_waiting': 'cache-cliff: waiting for the first model call',
    },
    'time_format': '%H:%M',     # cache expiry time in the stats line
    'time_zone': '',            # IANA zone for that time, e.g. "Asia/Jerusalem"; '' = the system's local time
    'money_small_below': 0.01,  # sums below this show 4 decimals instead of 2
    'ledger': True,             # record trims and cache-cliff's own texts in <state_dir>/ledger.sqlite for /cache-cliff:gain
    'local_currency': '',       # /cache-cliff:gain also shows the net sum in this currency, e.g. "₪"; '' = dollars only
    'local_per_usd': 0,         # units of local_currency per dollar, e.g. 3.32; 0 = dollars only
    'gain_texts': {
        'empty': 'cache-cliff gain: nothing recorded yet ({path}). Rows appear after trims and hints.',
        'head': 'cache-cliff gain since {since}, {sessions} sessions (list prices, cache write + reads until compaction):',
        'trims': '- trimmed {n} Bash outputs, {chars} characters kept out of the context: saved {usd}',
        'texts': '- its own texts (rule, hints, stats lines): {n} texts, {chars} characters: cost {usd}',
        'paid_off': 'cache-cliff paid off by {usd}{local}',
        'cost_more': 'cache-cliff cost {usd}{local} more than it saved',
        'local': ' (≈ {currency}{sum})',
        'no_transcript': '({n} sessions without a transcript: counted with the write only)',
        'note': 'Not counted: moving to a fresh session after a hint, and the re-reads a trim may cause.',
    },
    # --- Measured from your session's transcript; set only to override the measurement ---
    'fresh_start_tokens': 0,    # S: 0 = the context of this session's first model call
    'miss_rate': 0,             # tokens written per step as a share of the context now; 0 = measured (mean writes of the latest warm steps / C)
    'cache_ttl_minutes': 0,     # 0 = detected: 1h cache writes in the transcript -> 60, else 5; without a transcript 60 (subscription default)
    # --- Documented by Anthropic ---
    'compact_window': 0,        # 0 = detected from CLAUDE_CODE_AUTO_COMPACT_WINDOW, autoCompactWindow settings, or auto
    'auto_compact_tokens': 400_000,   # "auto" on current 1M models (Claude Code 2.1.334 changelog)
    'disabled_1m_window': 200_000,    # CLAUDE_CODE_DISABLE_1M_CONTEXT=1 (model config page)
    'context_windows': {},      # override or add models: {"id": tokens}; unknown models show no window share
    'output_prices': {},        # override or add output prices: {"id": usd} or tiers [[up_to, usd], [null, usd]]
    'prices': {},               # override or add models: {"id": [input, w5m, w1h, hit]} or tiers [[up_to, [..]], [null, [..]]]
    'price_multiplier': 1.0,    # 1.1 for US-only inference (inference_geo), see the pricing page; scales both sums
    'image_patch_px': 28,       # visual token = 28x28 px patch: https://platform.claude.com/docs/en/build-with-claude/vision
    'image_max_edge': 2576,     # high-resolution tier (Claude 4.7 and later); standard tier: 1568
    'image_max_visual_tokens': 4784,  # high-resolution tier; standard tier: 1568
    # --- Estimate where no transcript exists (Claude Projects threads). Off: nothing there is measured ---
    # Measured 2026-12-14 on 771 local Claude Code sessions, calibrated on half, checked on the other half (docs/evidence.md)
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
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        f = float(e)
        return int(f) if isinstance(v, int) and f.is_integer() else f
    if isinstance(v, list): return e if isinstance(e, list) else [x.strip() for x in str(e).split(',') if x.strip()]
    return e


ENUMS = {'show_to': ['auto', 'user', 'model', 'both'], 'surface': ['auto', 'cli', 'project'],
         'stats_in_reply': ['auto', 'on', 'off'], 'project_handoff': ['self', 'advise'], 'stats_style': ['auto', 'full', 'short'],
         'worker_model_default': ['', 'caller', 'haiku', 'sonnet', 'opus', 'fable'],
         'worker_model_min': ['haiku', 'sonnet', 'opus', 'fable'], 'worker_model_max': ['haiku', 'sonnet', 'opus', 'fable'],
         'worker_effort': ['low', 'medium', 'high', 'xhigh', 'max']}
MODEL_RANK = ['haiku', 'sonnet', 'opus', 'fable']   # cheapest first, by Anthropic list prices
STATS_PARTS = ['context', 'compacted', 'cache', 'turn', 'session', 'subagents', 'next', 'agents', 'files']
OLD_NAMES = {}
# Strict mode (stop the prompt once and show the hint) was removed in 0.2.9: the handoff is written in the old session,
# so stopping the prompt saved almost nothing (replay 2026-12-14: $67.21 vs $65.03). Its settings are ignored.
REMOVED = {'on_hint', 'strict_on', 'strict_text', 'block_on', 'block_text'}


def _legacy(k, v):
    """Old setting names as their new names."""
    return OLD_NAMES.get(k, k), v


CONFIG_ERRORS = []      # filled by load_settings_sources; shown at session start and by /cache-cliff:settings


def _json_type(v):
    return 'boolean' if isinstance(v, bool) else 'number' if isinstance(v, (int, float)) else \
        'string' if isinstance(v, str) else 'array' if isinstance(v, list) else 'object'


def config_schema():
    """JSON Schema of cache-cliff.json, derived from DEFAULTS (schemas/cache-cliff.schema.json is generated from it)."""
    props = {}
    for k, v in DEFAULTS.items():
        p = {'type': _json_type(v), 'default': v}
        if k in ENUMS: p['enum'] = ENUMS[k]
        if isinstance(v, list): p['items'] = {'type': 'string', **({'enum': STATS_PARTS} if k == 'stats_parts' else {})}
        if k == 'stats_texts': p.update(properties={x: {'type': 'string'} for x in v}, additionalProperties=False)
        props[k] = p
    return {'$schema': 'https://json-schema.org/draft/2020-12/schema',
            '$id': 'https://github.com/igor-markin/cache-cliff/blob/main/schemas/cache-cliff.schema.json',
            'title': 'cache-cliff settings', 'type': 'object', 'properties': props, 'additionalProperties': False}


def config_problems(k, v):
    """Why value v is not valid for setting k, or None."""
    if k not in DEFAULTS: return f'unknown setting "{k}"'
    want = _json_type(DEFAULTS[k])
    if _json_type(v) != want: return f'"{k}" must be a {want} (got {json.dumps(v, ensure_ascii=False)[:60]})'
    if k in ENUMS and v not in ENUMS[k]: return f'"{k}" must be one of {", ".join(ENUMS[k])} (got "{v}")'
    if want == 'number' and v < 0: return f'"{k}" must not be negative (got {v})'
    if want == 'array' and not all(isinstance(x, str) for x in v): return f'"{k}" must be a list of strings'
    if k == 'stats_parts' and any(x not in STATS_PARTS for x in v):
        return f'"stats_parts" items must be among {", ".join(STATS_PARTS)}'
    if k == 'stats_texts':
        bad = [x for x in v if x not in DEFAULTS['stats_texts'] or not isinstance(v[x], str)]
        if bad: return f'"stats_texts" has unknown or non-text keys: {", ".join(bad)}'
    return None


def load_settings_sources(env=os.environ):
    """{key: (value, source)}. Precedence: CACHE_CLIFF_* env > plugin options (/plugin → Configure options: hook env
    CLAUDE_PLUGIN_OPTION_*, or pluginConfigs in ~/.claude/settings.json) > <project>/.claude/cache-cliff.json >
    ~/.claude/cache-cliff.json > default. Invalid values are skipped and listed in CONFIG_ERRORS."""
    del CONFIG_ERRORS[:]
    home = env.get('HOME') or os.path.expanduser('~')
    out = {k: (v, 'default') for k, v in DEFAULTS.items()}
    for path, label in ((os.path.join(home, '.claude', 'cache-cliff.json'), '~/.claude/cache-cliff.json'),
                        (os.path.join(env.get('CLAUDE_PROJECT_DIR', '.'), '.claude', 'cache-cliff.json'),
                         '<project>/.claude/cache-cliff.json')):
        try:
            with open(path, encoding='utf-8') as f: d = json.load(f)
        except OSError: continue
        except ValueError as e:
            CONFIG_ERRORS.append(f'{label}: not valid JSON ({e})'); continue
        if not isinstance(d, dict):
            CONFIG_ERRORS.append(f'{label}: must be a JSON object'); continue
        for k, v in d.items():
            if k in REMOVED: continue
            k, v = _legacy(k, v)
            bad = config_problems(k, v)
            if bad: CONFIG_ERRORS.append(f'{label}: {bad}')
            else: out[k] = (v, label)
    try:
        with open(os.path.join(home, '.claude', 'settings.json'), encoding='utf-8') as f:
            opts = ((json.load(f).get('pluginConfigs') or {}).get(PLUGIN_ID) or {}).get('options') or {}
    except (OSError, ValueError, AttributeError): opts = {}
    for k, v in DEFAULTS.items():
        if isinstance(v, dict): continue
        names = [o for o, n in OLD_NAMES.items() if n == k] + [k]    # the new name wins over the old one
        for val, label in [x for n in names for x in ((opts.get(n), 'plugin options'),
                                                      (env.get('CLAUDE_PLUGIN_OPTION_' + n.upper()), 'plugin options'))] + \
                          [(env.get('CACHE_CLIFF_' + n.upper()), 'env CACHE_CLIFF_' + n.upper()) for n in names]:
            if val in (None, ''): continue
            val = _legacy(k, val)[1]
            try: cast = _cast(v, val)
            except ValueError:
                CONFIG_ERRORS.append(f'{label}: "{k}" must be a {_json_type(v)} (got "{val}")'); continue
            bad = config_problems(k, cast)
            if bad: CONFIG_ERRORS.append(f'{label}: {bad}')
            else: out[k] = (cast, label)
    return out


def load_settings(env=os.environ):
    s = {k: v for k, (v, _) in load_settings_sources(env).items()}
    # 'caller' is the plugin-option spelling of '': Claude Code rejects a plugin whose userConfig has an empty option.
    if s.get('worker_model_default') == 'caller': s['worker_model_default'] = ''
    return s


def fmt_settings_report(env=os.environ):
    """Markdown table of every effective setting, its source, and how to change it."""
    rows = ['| Setting | Value | Source |', '|---|---|---|']
    for k, (v, src) in load_settings_sources(env).items():
        val = json.dumps(v, ensure_ascii=False)
        if len(val) > 80: val = val[:77] + '…'
        rows.append(f'| `{k}` | `{val}` | {src} |')
    if CONFIG_ERRORS: rows += ['', '**Ignored, not valid:**'] + [f'- {e}' for e in CONFIG_ERRORS]
    return ('cache-cliff settings, highest priority first: `CACHE_CLIFF_<NAME>` environment variable; plugin options '
            '(`/plugin` → Installed → cache-cliff → Configure options); `<project>/.claude/cache-cliff.json`; '
            '`~/.claude/cache-cliff.json`; default. Lists are comma-separated in env.\n\n' + '\n'.join(rows))


def _ts(s):
    try: return datetime.datetime.fromisoformat(str(s).replace('Z', '+00:00')).timestamp()
    except ValueError: return None


def read_usage(path):
    """Model calls of the main conversation since the last compaction: [(epoch, model, usage)], and the epoch of
    the last of them (the cache lives from the last model call, not from a later queue or user line).
    A call already seen before a compaction is skipped: after a compact_boundary a transcript can re-write the
    earlier history (replay 2026-12-14: 799 repeated uuids in one session), and those copies are not new calls."""
    calls, seen, last, before = [], {}, None, set()
    with open(path, encoding='utf-8', errors='ignore') as f:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            at = _ts(d.get('timestamp'))
            if d.get('isSidechain'): continue
            if d.get('type') == 'system' and d.get('subtype') == 'compact_boundary':
                before.update(seen)
                calls, seen = [], {}
                continue
            m = d.get('message') or {}
            if d.get('type') != 'assistant' or not m.get('usage') or at is None: continue
            key = m.get('id') or d.get('uuid')
            if key in before: continue
            if last is None or at > last: last = at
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
    h1 = any(((x[2].get('cache_creation') or {}).get('ephemeral_1h_input_tokens') or 0) > 0 for x in calls)
    ttl = s['cache_ttl_minutes'] or (60 if h1 else 5)   # 5 min is the documented default TTL
    # miss = tokens written per warm step / current context. Writes on a warm step are new content (tool results,
    # replies), so their size does not scale with the context: costs() writes the same D = miss * C on both sides.
    # Only warm steps count: the first call and re-writes after an idle gap are priced separately (first step).
    warm = [b for a, b in zip(calls, calls[1:]) if b[0] - a[0] <= ttl * 60] or calls[1:]
    warm = warm[-WRITE_WINDOW:]
    write = sum(x[2].get('cache_creation_input_tokens') or 0 for x in warm)
    if s['miss_rate']: miss = s['miss_rate']
    elif len(calls) >= s['miss_rate_min_calls'] and warm and c: miss = write / len(warm) / c
    else: miss = None
    return c, S, miss, ttl, model.split('[')[0]


WRITE_WINDOW = 20   # warm steps (the latest) that measure the tokens written per step


def _side(c, n, d, ttl, first_cold, price):
    """USD of n steps starting from context c, writing d new tokens per step (the context grows by d each step)."""
    inp, w5, w1, hit = price
    w = (w1 if ttl >= 60 else w5) / inp       # documented: 5m write 1.25x input, 1h write 2x input
    r = hit / inp
    tokens = sum((c + k * d) * r + d * w for k in range(n))
    if first_cold and n: tokens += (c + d) * w - (c * r + d * w)    # the first step re-writes everything
    return tokens * inp / 1e6


def _handoff_turn(c, H, ttl, cold, price, out):
    """USD of the turn that writes the handoff in the old session: context c read (re-written if the cache
    expired) plus H output tokens."""
    inp, w5, w1, hit = price
    return (c * ((w1 if ttl >= 60 else w5) if cold else hit) + H * (out or 0)) / 1e6


def payoff_steps(c, S, H, miss, ttl, pause_min, price, price_fresh=None, limit=100, handoff_out=None, out=None):
    """Fewest steps after which a fresh session costs less than staying: the fresh side pays its first write
    of S + H, then each step re-reads less. None if it does not pay off within `limit` steps."""
    for n in range(1, limit + 1):
        stay, fresh = costs(c, S, H, n, miss, ttl, pause_min, price, price_fresh, handoff_out=handoff_out, out=out)
        if fresh < stay: return n
    return None


def costs(c, S, H, n, miss, ttl, pause_min, price, price_fresh=None, mult=1.0, handoff_out=None, out=None):
    """USD for the next n steps: staying (context c) vs a fresh session (S + H). Each side is priced at the
    tier for its own prompt length. Both sides write the same D = miss * c new tokens per step (see measure).
    The fresh side always pays the turn that writes the handoff in this session, before the fresh one starts.
    handoff_out None: you start fresh before this turn (the stats line: before your next prompt). Staying pays this turn, cold if the cache expired; so does the handoff turn (out = output price
    per MTok, for its H tokens).
    handoff_out = output price per MTok: this turn runs here anyway (the hint), so its cost, a cold
    re-write included, is the same on both sides and is left out. Both sides count the n steps after it, and
    the handoff turn after it reads c warm."""
    d = miss * c
    cold = handoff_out is None and pause_min > ttl
    stay = _side(c, n, d, ttl, cold, price)
    fresh = _handoff_turn(c, H, ttl, cold, price, out if handoff_out is None else handoff_out) \
        + _side(S + H, n, d, ttl, True, price_fresh or price)
    return stay * mult, fresh * mult


def out_rate(model, s, prompt_tokens=0):
    """Output list price per MTok of `model` (default_model when it has none) for a request of prompt_tokens."""
    outs = s.get('output_prices') or {}
    o = outs.get(model, OUTPUT_PRICES.get(model))
    if o is None: o = outs.get(s['default_model'], OUTPUT_PRICES.get(s['default_model'], 0))
    if not isinstance(o, (int, float)): o = next((v for up, v in o if up is None or prompt_tokens <= up), o[-1][1])
    return o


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
    """The point from _compact_window, lowered by CLAUDE_AUTOCOMPACT_PCT_OVERRIDE ("the percentage (1-100) of the
    auto-compact window at which auto-compaction triggers", env-vars docs). The percentage is of the window less
    COMPACT_OUTPUT_RESERVE: measured 2026-12-14 in a Claude Projects thread (get_session autocompact_state):
    window 500,000 and 80% gave effective_window 480,000 and threshold 384,000."""
    cw, src = _compact_window(model, s, env)
    if not cw or src in ('your setting', 'auto-compact off'): return cw, src
    for e in [env] + [f.get('env') or {} for f in _settings_files(env)]:
        try: pct = float(str(e.get('CLAUDE_AUTOCOMPACT_PCT_OVERRIDE', '')).strip())
        except ValueError: continue
        if 1 <= pct < 100: return min(cw, int((cw - COMPACT_OUTPUT_RESERVE) * pct / 100)), PCT_SOURCE.format(pct=pct)
        break
    return cw, src


def _compact_window(model, s, env=os.environ):
    """(tokens, source) at which Claude Code compacts this session, from what is configured: your
    compact_window setting; auto-compact off (the window); CLAUDE_CODE_AUTO_COMPACT_WINDOW;
    modelSettings[model].autoCompactWindow / autoCompactWindow in settings files (local, project, user);
    200K with CLAUDE_CODE_DISABLE_1M_CONTEXT; else the documented `auto`. Every value is capped at the window,
    which CLAUDE_CODE_DISABLE_1M_CONTEXT makes 200K ("Claude Code caps that window at the model's context window",
    model config). Not visible here: --autocompact, managed settings, a size saved only to your claude.ai account."""
    win = window(model, s)
    files = list(_settings_files(env))
    envs = [env] + [f.get('env') or {} for f in files]
    no_1m = win >= 1_000_000 and any(str(e.get('CLAUDE_CODE_DISABLE_1M_CONTEXT', '')).strip() in ('1', 'true') for e in envs)
    if no_1m: win = int(s.get('disabled_1m_window') or DISABLED_1M_WINDOW)
    cap = (lambda n: min(n, win) if win else n)
    if s.get('compact_window'): return cap(int(s['compact_window'])), 'your setting'
    off = any(str(e.get(k, '')).strip() in ('1', 'true') for e in envs for k in ('DISABLE_AUTO_COMPACT', 'DISABLE_COMPACT'))
    if off or any(f.get('autoCompactEnabled') is False for f in files):
        return (win, 'auto-compact off') if win else (0, '')
    for e in envs:
        v = _tokens(e.get('CLAUDE_CODE_AUTO_COMPACT_WINDOW'))
        if isinstance(v, int): return cap(v), 'CLAUDE_CODE_AUTO_COMPACT_WINDOW'
    for f in files:
        for v in (((f.get('modelSettings') or {}).get(model) or {}).get('autoCompactWindow'), f.get('autoCompactWindow')):
            v = _tokens(v)
            if isinstance(v, int): return cap(v), 'autoCompactWindow'
            if v == 'auto': break
    if no_1m: return win, 'CLAUDE_CODE_DISABLE_1M_CONTEXT'
    if model in AUTO_COMPACT: return cap(int(s.get('auto_compact_tokens') or AUTO_COMPACT[model])), 'auto'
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


def cache_state(pause, ttl, s=DEFAULTS):
    """'expired' after an idle break longer than the TTL, else whole minutes of the TTL left."""
    return text(s, 'cache_expired_text') if pause > ttl else text(s, 'cache_warm_text', left=int(ttl - pause), ttl=ttl)


def clock(s, ts):
    """ts formatted with time_format in time_zone (the system's local time when empty or unknown)."""
    fmt = s.get('time_format') or '%H:%M'
    tz = s.get('time_zone') or ''
    if tz:
        try:
            from zoneinfo import ZoneInfo
            import datetime
            return datetime.datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime(fmt)
        except Exception: pass
    lt = time.localtime(ts)
    return time.strftime(fmt, lt) + (' UTC' if not tz and lt.tm_gmtoff == 0 else '')


def stats_in_reply(s, prompt=''):
    """In Projects a turn also starts for a GitHub event, a scheduled check or another session's report; only a
    person's message gets the line there (its wake has from="human"), so the line is not repeated on every event."""
    v = s.get('stats_in_reply', 'auto')
    on = surface(s) == 'project' if v == 'auto' else v == 'on'
    return on and human_prompt(prompt)


def text(s, key, **kw):
    """A user-facing text setting with its {fields} filled in; falls back to the default text if yours has an
    unknown field."""
    t = s.get(key)
    if t is None: t = DEFAULTS[key]
    try: return str(t).format(**kw)
    except (KeyError, IndexError, ValueError): return str(DEFAULTS[key]).format(**kw)


def piece(s, key, **kw):
    t = {**DEFAULTS['stats_texts'], **(s.get('stats_texts') or {})}.get(key, '')
    try: return str(t).format(**kw)
    except (KeyError, IndexError, ValueError): return DEFAULTS['stats_texts'][key].format(**kw)


def state_dir(s=None):
    return os.path.expanduser((s or {}).get('state_dir') or STATE_DIR)


def advice(where, s=None):
    s = s or DEFAULTS
    key = 'advice_cli'
    if where == 'project':
        key = 'advice_project_self' if s.get('project_handoff', DEFAULTS['project_handoff']) == 'self' else 'advice_project'
    return s.get(key) or DEFAULTS[key]


def handoff_path(s, sid='', now=None, env=os.environ):
    """A new file in work_dir named by handoff_file; an existing file is never reused (-2, -3 are added)."""
    now = now or time.time()
    wd = s.get('work_dir') or DEFAULTS['work_dir']
    base = wd if os.path.isabs(os.path.expanduser(wd)) else os.path.join(env.get('CLAUDE_PROJECT_DIR') or os.getcwd(), wd)
    base = os.path.expanduser(base)
    safe = ''.join(ch for ch in str(sid) if ch.isalnum() or ch in '-_')
    name = text(s, 'handoff_file', date=time.strftime('%Y-%m-%d', time.localtime(now)),
                time=time.strftime('%H%M', time.localtime(now)), session8=safe[:8] or 'session', session=safe or 'session')
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(base, name), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(base, f'{stem}-{n}{ext}')
    return path


def handoff_prompt(s, sid='', now=None, env=os.environ, state=None):
    """Creates the new handoff file from the template (frontmatter filled with measured values) and returns
    the instruction for Claude."""
    now = now or time.time()
    path = handoff_path(s, sid, now, env)
    model, c = '', 0
    for t in glob.glob(os.path.join(env.get('HOME') or os.path.expanduser('~'), '.claude', 'projects', '*', f'{sid}.jsonl')) if sid else []:
        calls, _ = read_usage(t)
        if calls: c, _, _, _, model = measure(calls, s)
    fields = dict(created=iso_time(now), session=sid or 'unknown', project_dir=env.get('CLAUDE_PROJECT_DIR') or os.getcwd(),
                  model=model or 'unknown', context_tokens=c)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'x', encoding='utf-8') as f: f.write(template(s, 'handoff').format(**fields))
    if state is not None: state['handoff'] = path      # the Stop hook checks the reply against this path
    latest = s.get('handoff_latest')
    latest = DEFAULTS['handoff_latest'] if latest is None else latest
    also = text(s, 'handoff_latest_text', path=os.path.join(os.path.dirname(path), latest)) if latest else ''
    return text(s, 'handoff_prompt', handoff_tokens=s['handoff_tokens'], work_dir=s.get('work_dir') or DEFAULTS['work_dir'],
                handoff_file=path, latest=also)


# ---------------------------------------------------------------- strict files: templates and validators

KINDS = {'handoff': 'cache_cliff_handoff', 'worker': 'cache_cliff_result'}
PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def iso_time(now=None):
    import datetime
    return datetime.datetime.fromtimestamp(now or time.time()).astimezone().isoformat(timespec='seconds')


def template_path(s, kind):
    own = s.get(f'{kind}_template')
    name = {'handoff': 'handoff.md', 'worker': 'worker-result.md'}[kind]
    return os.path.expanduser(own) if own else os.path.join(PLUGIN_ROOT, 'templates', name)


def template(s, kind):
    with open(template_path(s, kind), encoding='utf-8') as f: return f.read()


def split_doc(t):
    """(frontmatter [(key, value)], [(header, body)]) of a markdown file, or (None, None) without frontmatter."""
    lines = t.split('\n')
    if not lines or lines[0].strip() != '---': return None, None
    try: end = lines.index('---', 1)
    except ValueError: return None, None
    fm = []
    for ln in lines[1:end]:
        k, _, v = ln.partition(':')
        fm.append((k.strip(), v.strip()))
    secs, cur, inside = [], None, False
    for ln in lines[end + 1:]:
        if ln.startswith('```'): inside = not inside
        if ln.startswith('# ') and not inside:
            cur = [ln[2:].strip(), []]; secs.append(cur)
        elif cur is not None: cur[1].append(ln)
        elif ln.strip(): secs.append(['(text before the first header)', [ln]])
    return fm, [(h, '\n'.join(b).strip()) for h, b in secs]


def doc_kind(t):
    head = t[:400]
    return next((k for k, key in KINDS.items() if f'\n{key}:' in head), None)


def validate_doc(t, s, kind):
    """Problems of a handoff or clean-worker file against its template and rules; [] = valid."""
    want_fm, want_secs = split_doc(template(s, kind))
    fm, secs = split_doc(t)
    if fm is None: return ['the file must start with the frontmatter block between two "---" lines']
    p = []
    keys, want_keys = [k for k, _ in fm], [k for k, _ in want_fm]
    if keys != want_keys: p.append(f'frontmatter keys must be exactly {", ".join(want_keys)} in this order (found {", ".join(keys) or "none"})')
    for k, v in fm:
        if k in want_keys and not v: p.append(f'frontmatter "{k}" is empty')
    heads, want = [h for h, _ in secs], [h for h, _ in want_secs]
    if heads != want: p.append(f'headers must be exactly "# {", # ".join(want)}" in this order (found "# {", # ".join(heads) or "none"}")')
    body = dict(secs)
    for h in want:
        b = body.get(h)
        if b is None: continue
        if '<fill in' in b: p.append(f'"# {h}" still has the "<fill in" placeholder')
        elif not b: p.append(f'"# {h}" is empty; write "none" if there is nothing')
        elif h in (s.get(f'{kind}_required') or []) and b.lower() == 'none': p.append(f'"# {h}" is required and may not be "none"')
        elif b.lower() != 'none':
            rows = [x for x in b.split('\n') if x.strip()]
            if h in (s.get(f'{kind}_numbered') or []) and not all(re.match(r'\s*(\d+\.|-|\*)\s', x) for x in rows) \
                    or h in (s.get(f'{kind}_numbered') or []) and not re.match(r'\d+\.\s', rows[0]):
                p.append(f'"# {h}" must be a numbered list: "1. ...", "2. ..."')
            if h in (s.get(f'{kind}_code') or []) and '```' not in b: p.append(f'"# {h}" must put each command in a ``` code block')
            if h in (s.get(f'{kind}_one_line') or []) and len(rows) != 1: p.append(f'"# {h}" must be exactly one line ({len(rows)} now)')
    if kind == 'handoff':
        tokens = len(t) / (s.get('chars_per_token') or 2.2)
        if tokens > s['handoff_tokens']:
            p.append(f'it is about {tokens:,.0f} tokens ({len(t):,} characters / {s.get("chars_per_token") or 2.2}); '
                     f'the limit is {s["handoff_tokens"]:,} (setting handoff_tokens): shorten it')
    return p


def worker_path(s, agent='', now=None, cwd=None, env=os.environ):
    now = now or time.time()
    wd = os.path.expanduser(s.get('work_dir') or DEFAULTS['work_dir'])
    base = wd if os.path.isabs(wd) else os.path.join(cwd or env.get('CLAUDE_PROJECT_DIR') or os.getcwd(), wd)
    safe = ''.join(ch for ch in str(agent) if ch.isalnum() or ch in '-_')
    name = text(s, 'worker_file', date=time.strftime('%Y-%m-%d', time.localtime(now)),
                time=time.strftime('%H%M', time.localtime(now)), agent8=safe[:8] or 'agent', agent=safe or 'agent')
    stem, ext = os.path.splitext(name)
    path, n = os.path.join(base, name), 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(base, f'{stem}-{n}{ext}')
    return path


def worker_start(ev, s, st, now=None):
    """SubagentStart of the clean-worker: create its result file from the template; return its instruction."""
    path = worker_path(s, ev.get('agent_id') or '', now, ev.get('cwd'))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'x', encoding='utf-8') as f:
        f.write(template(s, 'worker').format(created=iso_time(now), session=ev.get('session_id') or 'unknown',
                                             project_dir=ev.get('cwd') or os.getcwd()))
    st.setdefault('workers', {})[ev.get('agent_id') or 'agent'] = path
    msg = checked(s, 'clean-worker instruction', text(s, 'worker_start_text', path=path, lines=s['worker_reply_max_lines'],
                                                     chars=s['worker_reply_max_chars']), 'worker_start_text', one_line=True)
    return msg + worker_rules(s, ev.get('cwd'))


def worker_rules(s, cwd=None, env=os.environ):
    """Text of worker_rules_file for the clean-worker's start context, cut at worker_rules_max_chars; '' when unset."""
    f = s.get('worker_rules_file') or ''
    if not f: return ''
    path = os.path.expanduser(f)
    if not os.path.isabs(path): path = os.path.join(cwd or env.get('CLAUDE_PROJECT_DIR') or os.getcwd(), path)
    try:
        with open(path, encoding='utf-8', errors='replace') as fh: rules = fh.read()
    except OSError as e:
        return text(s, 'worker_rules_missing_text', path=path, error=e.strerror or type(e).__name__)
    n = s.get('worker_rules_max_chars') or DEFAULTS['worker_rules_max_chars']
    rules = rules.strip()
    if len(rules) > n: rules = rules[:n].rstrip() + text(s, 'worker_rules_cut_text', n=n)
    return text(s, 'worker_rules_text', path=path, rules=rules) if rules else ''


def check_reply(msg, s, path=None):
    """Problems of a clean-worker reply: line 1 'File: <absolute path>' of a valid result file, then the summary."""
    rows = [x for x in str(msg or '').strip().split('\n')]
    p = []
    m = re.fullmatch(r'File: (\S.*)', rows[0].strip()) if rows and rows[0].strip() else None
    if not m: return ['the first line must be exactly "File: <absolute path of the result file>"']
    f = m.group(1).strip().strip('`')
    if path and os.path.abspath(f) != os.path.abspath(path): p.append(f'the file must be {path}')
    if not os.path.isabs(f): p.append('the path must be absolute')
    elif not os.path.exists(f): p.append(f'{f} does not exist')
    else:
        with open(f, encoding='utf-8', errors='ignore') as fh: bad = validate_doc(fh.read(), s, 'worker')
        if bad: p.append('the result file is not valid: ' + '; '.join(bad))
    summary = [x for x in rows[1:] if x.strip()]
    if not summary: p.append('add a summary of 1 to ' + str(s['worker_reply_max_lines']) + ' lines after the File line')
    if len(summary) > s['worker_reply_max_lines']: p.append(f'the summary has {len(summary)} lines; at most {s["worker_reply_max_lines"]}')
    n = sum(len(x) for x in summary)
    if n > s['worker_reply_max_chars']: p.append(f'the summary has {n} characters; at most {s["worker_reply_max_chars"]}')
    return p


def retry(st, key, s):
    """Counts attempts per file or reply; False once validate_retries is used up."""
    tries = st.setdefault('retries', {})
    tries[key] = tries.get(key, 0) + 1
    return tries[key] <= (s.get('validate_retries') or 0)


def check_written(ev, s, st):
    """PostToolUse on Write/Edit/MultiEdit of a handoff or clean-worker file: (output dict or None)."""
    if ev.get('tool_name') not in ('Write', 'Edit', 'MultiEdit'): return None
    path = (ev.get('tool_input') or {}).get('file_path') or ''
    try:
        with open(path, encoding='utf-8', errors='ignore') as f: t = f.read()
    except OSError: return None
    kind = doc_kind(t)
    if not kind: return None
    bad = validate_doc(t, s, kind)
    if not bad:
        st.get('retries', {}).pop(path, None)
        latest = s.get('handoff_latest')
        latest = DEFAULTS['handoff_latest'] if latest is None else latest
        if kind == 'handoff' and latest and os.path.basename(path) != latest:
            with open(os.path.join(os.path.dirname(path), latest), 'w', encoding='utf-8') as f: f.write(t)
        return None
    name = {'handoff': 'handoff', 'worker': 'clean-worker result'}[kind]
    if retry(st, path, s):
        return {'decision': 'block', 'reason': checked(s, 'file check', text(
            s, 'invalid_file_text', path=path, kind=name, template=template_path(s, kind), problems='; '.join(bad)), 'invalid_file_text')}
    return {'systemMessage': checked(s, 'file check', text(s, 'gave_up_text', what=path, n=s.get('validate_retries'),
                                                         problems='; '.join(bad)), 'gave_up_text')}


def check_handoff_reply(msg, s, path=None):
    """Problems of a /cache-cliff:handoff reply: line 1 the bare absolute path of the handoff file, then at most
    one line (the Next step line); [] = valid."""
    rows = [x.strip() for x in str(msg or '').strip().split('\n') if x.strip()]
    if not rows: return ['the reply is empty; line 1 must be the bare path of the handoff file']
    f, p = rows[0].strip('`'), []
    if path and (not os.path.isabs(f) or os.path.abspath(f) != os.path.abspath(path)):
        p.append(f'line 1 must be exactly {path}, with no other words')
    elif not os.path.isabs(f): p.append('line 1 must be only the absolute path of the handoff file, no other words')
    elif not os.path.exists(f): p.append(f'{f} does not exist')
    if len(rows) > 2: p.append(f'the reply has {len(rows)} lines; at most 2 (the path and the Next step line)')
    return p


def check_handoff_stop(ev, s, st):
    """Stop after /cache-cliff:handoff: (output dict or None). Clears the pending check once valid or given up."""
    path = st.get('handoff')
    if not path: return None
    bad = check_handoff_reply(ev.get('last_assistant_message'), s, path)
    if not bad:
        st.pop('handoff', None)
        return None
    if retry(st, 'handoff-reply-' + path, s):
        return {'decision': 'block', 'reason': checked(s, 'reply check', text(s, 'invalid_handoff_reply_text',
                                                                             problems='; '.join(bad)), 'invalid_handoff_reply_text')}
    st.pop('handoff', None)
    return {'systemMessage': checked(s, 'reply check', text(s, 'gave_up_text', what='the handoff reply',
                                                          n=s.get('validate_retries'), problems='; '.join(bad)), 'gave_up_text')}


WORKER = 'cache-cliff:clean-worker'


def model_family(m):
    """'haiku' / 'sonnet' / 'opus' / 'fable' for an alias or a full model id, else None."""
    m = str(m or '').lower()
    return next((f for f in MODEL_RANK if f in m), None)


def worker_model_range(s):
    """(cheapest, most expensive) allowed model for clean-worker; a reversed setting is read in order."""
    a = model_family(s.get('worker_model_min')) or MODEL_RANK[0]
    b = model_family(s.get('worker_model_max')) or MODEL_RANK[-1]
    return tuple(sorted((a, b), key=MODEL_RANK.index))


def worker_model(ev, s):
    """PreToolUse on Agent: (updated tool_input or None, asked, used) for a clean-worker call. Keeps the model the
    caller chose within worker_model_min..worker_model_max; uses worker_model_default when it named none."""
    ti = ev.get('tool_input') or {}
    if not isinstance(ti, dict) or ti.get('subagent_type') != WORKER: return None, None, None
    asked = ti.get('model') or ''
    fam = model_family(asked) or model_family(s.get('worker_model_default'))
    if fam is None: return None, asked, asked          # nothing asked, no default: the caller's model
    lo, hi = worker_model_range(s)
    used = MODEL_RANK[min(max(MODEL_RANK.index(fam), MODEL_RANK.index(lo)), MODEL_RANK.index(hi))]
    if model_family(asked) == used: return None, asked, asked
    return dict(ti, model=used), asked, used


NET_TOOLS = {'nc', 'ncat', 'netcat', 'ssh', 'scp', 'sftp', 'telnet', 'ftp', 'socat'}
SHELLS = {'sh', 'bash', 'zsh', 'dash', 'ksh'}


def net_write(cmd, depth=0):
    """Why a shell command would send data out of this machine, or None. A plain parse of the command line (shlex,
    split on | ; && ||), not a model: curl/wget uploads and non-GET methods, gh writes, git push, remote shells
    and copies. A line that cannot be parsed is treated as sending."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=';&|')
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError: return 'the command line could not be parsed'
    segs, cur = [], []
    for x in toks:
        if x and set(x) <= set(';&|'): segs.append(cur); cur = []
        else: cur.append(x)
    segs.append(cur)
    for seg in segs:
        while seg and (re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', seg[0]) or seg[0] in ('sudo', 'env', 'command', 'exec', 'nohup', 'time')):
            seg = seg[1:]
        if not seg: continue
        name, args = os.path.basename(seg[0]), seg[1:]
        if name in SHELLS and '-c' in args and depth < 3:
            i = args.index('-c')
            why = net_write(args[i + 1], depth + 1) if i + 1 < len(args) else None
            if why: return why
        elif name == 'eval': return 'eval runs text that cannot be checked'
        elif name == 'curl':
            for i, a in enumerate(args):
                m = re.match(r'^(?:-X|--request)=?(.*)$', a)
                if m:
                    method = (m.group(1) or (args[i + 1] if i + 1 < len(args) else '')).upper()
                    if method not in ('GET', 'HEAD', 'OPTIONS'): return f'curl {method or "request"}'
                if re.match(r'^(-d|--data.*|-F|--form.*|-T|--upload-file|--json)(=|$)', a) or re.match(r'^-[dFT].', a):
                    return 'curl sends data (' + a.split('=')[0] + ')'
        elif name == 'wget':
            for i, a in enumerate(args):
                if re.match(r'^--(post-data|post-file|body-data|body-file)', a): return 'wget sends data (' + a.split('=')[0] + ')'
                m = re.match(r'^--method=?(.*)$', a)
                if m and (m.group(1) or (args[i + 1] if i + 1 < len(args) else '')).upper() not in ('GET', 'HEAD'):
                    return 'wget non-GET method'
        elif name == 'gh':
            sub_ = args[0] if args else ''
            if sub_ == 'api':
                for i, a in enumerate(args):
                    m = re.match(r'^(?:-X|--method)=?(.*)$', a)
                    if m and (m.group(1) or (args[i + 1] if i + 1 < len(args) else '')).upper() not in ('GET', 'HEAD'):
                        return 'gh api non-GET method'
                    if re.match(r'^(-f|-F|--field|--raw-field|--input)(=|$)', a) or re.match(r'^-[fF].', a):
                        return 'gh api sends fields'
            elif not (len(args) >= 2 and args[1] in ('view', 'list', 'status', 'diff', 'checks')) and sub_ not in ('search', 'auth', 'help', '--version'):
                return f'gh {sub_} may change GitHub'
        elif name == 'git' and any(a in ('push', 'send-email') for a in args[:3]): return 'git ' + next(a for a in args[:3] if a in ('push', 'send-email'))
        elif name in NET_TOOLS: return name + ' connects to another machine'
        elif name == 'rsync' and any(re.match(r'^[^/.][^/]*:', a) for a in args if not a.startswith('-')): return 'rsync to a remote host'
    return None


def worker_bash_verdict(ev, s):
    """PreToolUse on Bash inside cache-cliff:clean-worker: deny when worker_bash is off, or when the command would
    send data out. Other agents and the main conversation: None."""
    if ev.get('agent_type') != WORKER or ev.get('tool_name') != 'Bash': return None
    if not s.get('worker_bash'): reason = text(s, 'worker_bash_text')
    else:
        why = net_write(str((ev.get('tool_input') or {}).get('command') or ''))
        if not why: return None
        reason = text(s, 'worker_net_text', why=why)
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': checked(s, 'worker Bash check', reason, 'worker_bash_text')}}


def worker_model_verdict(upd, asked, used, s, st):
    """PreToolUse output for a clean-worker call outside the model range, or None. Not updatedInput: on 14.12 a
    rewritten Agent input was refused live by auto mode (auto_mode_unchecked). It denies with the model to use; after
    validate_retries denials for the same asked model the call goes through as asked."""
    if not upd:                                 # in range: forget earlier denials
        st['retries'] = {k: v for k, v in (st.get('retries') or {}).items() if not k.startswith('model-')}
        return None
    if not retry(st, 'model-' + (asked or 'none'), s): return None
    lo, hi = worker_model_range(s)
    reason = checked(s, 'worker model', text(s, 'worker_model_text', used=used, asked=asked or 'none', min=lo, max=hi,
                                             default=s.get('worker_model_default') or "the caller's model"), 'worker_model_text')
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


AGENT_EFFORT = 'medium'   # `effort` in agents/clean-worker.md: what the worker runs at when the call names none


def worker_effort_verdict(ev, s, st):
    """PreToolUse output for a clean-worker call whose effort is not worker_effort, or None. The agent file sets
    medium; another setting is asked for through the Agent tool's effort parameter, like the model (a deny with the
    value to use, not updatedInput). After validate_retries denials the call goes through as asked."""
    ti = ev.get('tool_input') or {}
    if not isinstance(ti, dict) or ti.get('subagent_type') != WORKER: return None
    wanted = s.get('worker_effort') or AGENT_EFFORT
    asked = ti.get('effort') or AGENT_EFFORT
    if asked == wanted: return None
    if not retry(st, 'effort-' + asked, s): return None
    reason = checked(s, 'worker effort', text(s, 'worker_effort_text', wanted=wanted, asked=asked), 'worker_effort_text')
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                   'permissionDecisionReason': reason}}


def check_handback(ev, s, st):
    """PreToolUse on SubagentHandback inside the clean-worker: the report is tool_input.message (hooks reference,
    SubagentStop: "The report is that call's `message` input"). Denied with the list of problems until it matches."""
    if ev.get('agent_type') != WORKER or ev.get('tool_name') != 'SubagentHandback': return None
    aid = ev.get('agent_id') or 'agent'
    bad = check_reply((ev.get('tool_input') or {}).get('message'), s, (st.get('workers') or {}).get(aid))
    if not bad:
        st.setdefault('handback', {})[aid] = True
        return None
    if retry(st, 'reply-' + aid, s):
        return {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'permissionDecision': 'deny',
                                       'permissionDecisionReason': checked(s, 'reply check', text(
                                           s, 'invalid_reply_text', problems='; '.join(bad)), 'invalid_reply_text')}}
    st.setdefault('handback', {})[aid] = True
    return {'systemMessage': checked(s, 'reply check', text(s, 'gave_up_text', what='the clean-worker reply',
                                                          n=s.get('validate_retries'), problems='; '.join(bad)), 'gave_up_text')}


def check_worker_stop(ev, s, st):
    """SubagentStop of the clean-worker: (output dict or None). With SubagentHandback the report was already
    checked at PreToolUse, and last_assistant_message is only closing text."""
    aid = ev.get('agent_id') or 'agent'
    if (st.get('handback') or {}).get(aid): return None
    bad = check_reply(ev.get('last_assistant_message'), s, (st.get('workers') or {}).get(aid))
    if not bad: return None
    if retry(st, 'reply-' + aid, s):
        return {'decision': 'block', 'reason': checked(s, 'reply check', text(s, 'invalid_reply_text', problems='; '.join(bad)),
                                                      'invalid_reply_text')}
    return {'systemMessage': checked(s, 'reply check', text(s, 'gave_up_text', what='the clean-worker reply',
                                                          n=s.get('validate_retries'), problems='; '.join(bad)), 'gave_up_text')}


# ---------------------------------------------------------------- formatters: the only places that build output text
# Every user-facing or Claude-facing text is built here, from a setting, and checked by checked() before it is
# emitted. docs/formats.md documents each one; tests/test_formats.py holds a golden test for each.

LOG_FORMATS = {   # log_file lines: fixed, machine-readable, space-separated key=value after the surface
    'waiting': '{where} measured C={c} waiting for {need} calls to measure miss (have {have})',
    'estimate_off': '{where} no transcript; estimate off',
    'no_ratio': '{where} no transcript; estimate needs chars_per_token',
    'nothing_counted': '{where} no transcript, nothing counted yet',
    'worker_model': 'worker model asked={asked} used={used} range={lo}-{hi}',
    'run': '{where} {kind} C={c} S={S} miss={miss:.3f} ttl={ttl} pause={pause:.0f}m model={model} '
           'stay=${stay:.4f} fresh=${fresh:.4f} unsized={unsized} hint={hint}',
}
PLACEHOLDER = re.compile(r'\{[A-Za-z_][A-Za-z0-9_]*\}')


def checked(s, what, value, setting, one_line=False, shows_templates=False):
    """Runtime format check before anything is emitted: a non-empty string, no unfilled {field}, one line where
    the format is one line. A malformed value is never emitted: the format error message is, naming the setting."""
    problem = None
    if not isinstance(value, str) or not value.strip(): problem = 'it is empty'
    elif not shows_templates and PLACEHOLDER.search(value): problem = f'it has the unfilled field {PLACEHOLDER.search(value).group(0)}'
    elif one_line and '\n' in value.strip(): problem = 'it must be one line'
    if problem is None: return value
    return text(s, 'format_error_text', what=what, problem=problem, setting=setting)


HOOK_FIELDS = {   # what each hook may return, per https://code.claude.com/docs/en/hooks (the events cache-cliff uses)
    'SessionStart': {'additionalContext'},
    'UserPromptSubmit': {'additionalContext'},
    'PostToolUse': {'additionalContext', 'updatedToolOutput'},
    'SubagentStart': {'additionalContext'},
    'PreToolUse': {'permissionDecision', 'permissionDecisionReason', 'updatedInput'},
    'Stop': set(),
    'SubagentStop': set(),
}
DECISION_EVENTS = {'UserPromptSubmit', 'PostToolUse', 'Stop', 'SubagentStop'}


def hook_output_problems(event, out):
    """Why a hook's JSON output does not match the documented shape for its event, or None."""
    if not isinstance(out, dict) or not out: return 'it must be a non-empty JSON object'
    extra = set(out) - {'systemMessage', 'decision', 'reason', 'hookSpecificOutput'}
    if extra: return 'unknown top-level fields ' + ', '.join(sorted(extra))
    for k in ('systemMessage', 'reason'):
        if k in out and not (isinstance(out[k], str) and out[k].strip()): return k + ' must be non-empty text'
    if 'decision' in out:
        if event not in DECISION_EVENTS: return 'decision is not allowed for ' + event
        if out['decision'] != 'block' or 'reason' not in out: return 'decision must be "block" with a reason'
    h = out.get('hookSpecificOutput')
    if h is not None:
        if not isinstance(h, dict) or h.get('hookEventName') != event: return 'hookSpecificOutput.hookEventName must be ' + event
        extra = set(h) - {'hookEventName'} - HOOK_FIELDS.get(event, set())
        if extra: return 'hookSpecificOutput fields not allowed for ' + event + ': ' + ', '.join(sorted(extra))
        if 'additionalContext' in h and not (isinstance(h['additionalContext'], str) and h['additionalContext'].strip()):
            return 'additionalContext must be non-empty text'
        if 'permissionDecision' in h and (h['permissionDecision'] not in ('allow', 'deny', 'ask')
                                          or not str(h.get('permissionDecisionReason') or '').strip()):
            return 'permissionDecision must be allow, deny or ask, with a permissionDecisionReason'
        if 'updatedInput' in h and not (isinstance(h['updatedInput'], dict) and h['updatedInput']):
            return 'updatedInput must be a non-empty object'
        u = h.get('updatedToolOutput')
        if u is not None and not (isinstance(u, dict) and isinstance(u.get('stdout'), str) and isinstance(u.get('stderr'), str)):
            return 'updatedToolOutput must keep the Bash shape (stdout and stderr text)'
    return None


def emit(event, out, s=DEFAULTS):
    """The only way a hook prints: the JSON output is checked against the documented shape first. A malformed
    output is never printed; the user is told instead (format_error_text)."""
    bad = hook_output_problems(event, out)
    if bad:
        out = {'systemMessage': text(s, 'format_error_text', what=event + ' output', problem=bad, setting='(code)')}
    else: ledger_add(s, 'added', model_text_chars(out))
    print(json.dumps(out, ensure_ascii=False))


def fmt_log(key, **kw):
    """One log_file line body (the timestamp is added by fmt_log_line)."""
    return LOG_FORMATS[key].format(**kw)


def fmt_log_line(body, now=None):
    """<UTC ISO-8601 time>Z <body>"""
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now or time.time())) + ' ' + body


def fmt_money(x, s=DEFAULTS):
    """$1,234.56; below money_small_below: $0.0042."""
    small = s.get('money_small_below')
    return f'${x:,.4f}' if x < (DEFAULTS['money_small_below'] if small is None else small) else f'${x:,.2f}'


money = fmt_money


def fmt_hint(s, where, est, c, S, H, miss, ttl, pause, model, stay, fresh, cw, src, image_tokens=0, unsized=0, payoff=None,
             runs_here=False):
    """The break-even hint (settings hint_*)."""
    if model == 'unknown': model = f'model unknown, priced as {s["default_model"]}'
    elif model not in PRICES and model not in (s.get('prices') or {}): model = f'{model}, priced as {s["default_model"]}'
    cold = text(s, 'hint_cold_text', idle=int(pause), ttl=ttl) if pause > ttl else ''
    share = text(s, 'hint_share_text', pct=f'{c / cw:.1%}', compact=f'{cw:,}', source=src) if cw else ''
    warm = '' if pause > ttl else text(s, 'hint_warm_text', cache=cache_state(pause, ttl, s))
    if est:
        how = text(s, 'hint_estimate_text', calibration=s.get('estimate_calibration') or 1.0, start=f'{S:,}',
                   chars_per_token=s['chars_per_token'], images=f'{image_tokens:,}', error=s.get('estimate_error') or '')
        if unsized: how += text(s, 'hint_unsized_text', n=unsized)
    else:
        how = text(s, 'hint_measured_text', miss=f'{miss:.1%}')
    msg = text(s, 'hint_text', cold=cold, tokens=f'{c:,}', how=how, share=share, warm=warm, steps=s['steps_ahead'],
               after=text(s, 'hint_after_text') if runs_here else '', handoff_turn=text(s, 'hint_handoff_turn_text') if runs_here else '',
               stay=f'${stay:.2f}', fresh=f'${fresh:.2f}', start=f'{S:,}', handoff=f'{H:,}', model=model,
               advice=(text(s, 'hint_payoff_now_text') if payoff == 1 else text(s, 'hint_payoff_text', n=payoff, steps='steps') if payoff else '') + advice(where, s))
    return checked(s, 'hint', msg, 'hint_text')


def fmt_nudge(s, tool, chars):
    """Output-diet nudge after a big tool result (setting nudge_text)."""
    return checked(s, 'nudge', text(s, 'nudge_text', tool=tool or 'tool', chars=f'{chars:,}', search=s['search_tool'],
                                    long=s['long_output_chars']), 'nudge_text', one_line=True)


def fmt_trim_marker(s, omitted, total, path):
    """The line put where Bash output was cut (setting trim_marker)."""
    return checked(s, 'trim marker', text(s, 'trim_marker', omitted=f'{omitted:,}', total=f'{total:,}', path=path,
                                          search=s['search_tool']), 'trim_marker', one_line=True)


def fmt_stats(s, d):
    """Stats line after each reply (settings stats_parts, stats_separator, stats_texts) from the measured data d."""
    c, cw, src, win = d['c'], d['cw'], d['src'], d['win']
    pct = lambda n: f'{c / n:.0%}'
    style = s.get('stats_style', 'auto')
    if style == 'auto': style = 'short' if surface(s) == 'project' else 'full'
    if style == 'short' and cw:
        head = piece(s, 'short_context', est=piece(s, 'short_estimate') if d.get('est') else '',
                     tokens=f'{c / 1000:,.0f}', pct=pct(cw), compact=f'{cw / 1000:,.0f}')
    else:
        head = (piece(s, 'estimate') if d.get('est') else '') + piece(s, 'context', tokens=f'{c:,}')
        if src == 'auto-compact off': head += piece(s, 'compact_off', compact=f'{cw:,}', pct=pct(cw))
        elif cw: head += piece(s, 'compacts', compact=f'{cw:,}', pct=pct(cw),
                               source=piece(s, 'compacts_source', source=src) if src != 'window' else '')
        if win and win != cw: head += piece(s, 'window', window=f'{win:,}')
    sh = 'short_' if style == 'short' else ''
    parts = {'context': head,
             'compacted': piece(s, sh + 'compacted', time=d['compacted']) if d.get('compacted') else '',
             'cache': (piece(s, sh + 'cache_from', until=d['until']) if d['ttl'] >= 60 else piece(s, sh + 'cache_ttl', ttl=d['ttl']))
             if d.get('in_reply')
             else piece(s, sh + 'cache_warm', until=d['until']) if d['warm'] else piece(s, sh + 'cache_expired'),
             'turn': piece(s, 'turn', usd=fmt_money(d['turn'], s)) if d['turn'] is not None else '',
             'session': piece(s, 'session', usd=fmt_money(d['total'], s))
             + (piece(s, 'unpriced', n=d['unpriced']) if d['unpriced'] else '') if d['total'] is not None else ''}
    if d['runs']:
        what = ', '.join(f'{n} {k}' for k, n in d['kinds'])
        parts['subagents'] = piece(s, 'subagents', n=d['runs'], kinds=what, usd=fmt_money(d['runs_usd'], s))
    more = lambda k: piece(s, sh + 'turn_count', n=k) if k else ''
    n = d.get('agents') or {}
    if isinstance(n, list): n = agent_counts(n)
    if n:
        rank = MODEL_RANK + ['agent']
        parts['agents'] = piece(s, sh + 'agents', turn=more(d.get('agents_turn')),
                                models=', '.join(f'{k} {m}' for m, k in sorted(n.items(), key=lambda x: rank.index(x[0]) if x[0] in rank else len(rank))))
    if d.get('files'): parts['files'] = piece(s, sh + 'files', n=d['files'], files='file' if d['files'] == 1 else 'files',
                                              turn=more(d.get('files_turn')))
    if d.get('pending'): parts['next'] = piece(s, 'short_pending' if sh else 'price_pending')
    elif d.get('stay') is not None:
        parts['next'] = piece(s, sh + 'next', steps=s['steps_ahead'], stay=fmt_money(d['stay'], s), fresh=fmt_money(d['fresh'], s))
    order = s.get('stats_parts') or DEFAULTS['stats_parts']
    sep = s.get('stats_separator') if s.get('stats_separator') is not None else DEFAULTS['stats_separator']
    out = [parts[k] for k in order if parts.get(k)]
    return checked(s, 'stats line', piece(s, 'prefix') + sep.join(out), 'stats_texts', one_line=True) if out else None


def agent_counts(models):
    """{'sonnet': 2, 'haiku': 1} from a list of model families."""
    n = {}
    for m in models: n[m] = n.get(m, 0) + 1
    return n


def session_counts(st):
    """stats-line fields for the session's Agent calls by model and tool outputs saved to a file, with this turn's
    share: shown until the session ends, not only in the turn they happened (Projects, 15.12: a sonnet run and a trim
    vanished from the next turn's line)."""
    return dict(agents=st.get('session_agents') or {}, agents_turn=len(st.get('turn_agents') or []),
                files=st.get('session_files') or 0, files_turn=st.get('turn_trims') or 0)


def count_file(st):
    """One tool output that went to a file: this turn's and the session's counters."""
    st['turn_trims'] = (st.get('turn_trims') or 0) + 1
    st['session_files'] = (st.get('session_files') or 0) + 1


def count_agent(st, fam):
    """One Agent call by model family: this turn's list and the session's counts."""
    st.setdefault('turn_agents', []).append(fam)
    n = st.setdefault('session_agents', {})
    n[fam] = n.get(fam, 0) + 1


def fmt_status(s, d):
    """Claude Code status line (settings stats_texts status_*, stats_separator)."""
    if d is None: return checked(s, 'status line', piece(s, 'prefix') + piece(s, 'status_waiting'), 'stats_texts', True)
    c, cw, win = d['c'], d['cw'], d['win']
    sep = s.get('stats_separator') if s.get('stats_separator') is not None else DEFAULTS['stats_separator']
    line = piece(s, 'prefix') + piece(s, 'status_context', tokens=f'{c:,}') \
        + (piece(s, 'status_compacts', compact=f'{cw:,}', pct=f'{c / cw:.0%}') if cw else '') \
        + (piece(s, 'window', window=f'{win:,}') if win and win != cw else '') + sep + piece(s, 'status_cache', cache=d['cache'])
    if d.get('stay') is None: line += piece(s, 'status_measuring', have=d['have'], need=d['need'])
    else: line += piece(s, 'status_next', steps=s['steps_ahead'], stay=f'${d["stay"]:.2f}', fresh=f'${d["fresh"]:.2f}')
    return checked(s, 'status line', line, 'stats_texts', one_line=True)


def remember_model(ev, st):
    """Keeps the session's model from a hook payload that names it (PostToolUse, Stop; SessionStart and
    UserPromptSubmit do not in the 14.12 recordings), for the estimate when the transcript has no calls yet."""
    m = ev.get('model')
    if isinstance(m, dict): m = m.get('id') or ''
    if isinstance(m, str) and m.strip(): st['model'] = m.strip().split('[')[0]


def estimate(s, st):
    """(C, S, miss, ttl, model) without a transcript, from the characters and images counted in this session and
    your estimate settings; model 'unknown' is priced as default_model by rates()."""
    S = s['fresh_start_tokens'] or s['estimate_start_tokens']
    k = s.get('estimate_calibration') or 1.0
    c = int(k * (S + st.get('chars', 0) / s['chars_per_token'] + st.get('image_tokens', 0)))
    # No transcript shows the cache writes here. Claude Code requests the 1-hour TTL for the main conversation on a
    # Claude subscription within plan usage (code.claude.com/docs/en/prompt-caching#which-ttl-each-request-gets);
    # Claude Projects threads run on the person's subscription. Set cache_ttl_minutes to 5 for an API key or usage credits.
    return c, S, s['miss_rate'] or s['estimate_miss_rate'], s['cache_ttl_minutes'] or 60, st.get('model') or 'unknown'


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
            return None, fmt_log('waiting', where=where, c=c, need=s['miss_rate_min_calls'], have=len(calls))
    else:   # no transcript: only with your explicit estimate settings
        if not s.get('estimate_without_transcript'): return None, fmt_log('estimate_off', where=where)
        if not s.get('chars_per_token'): return None, fmt_log('no_ratio', where=where)
        if not st.get('chars') and not st.get('image_tokens'): return None, fmt_log('nothing_counted', where=where)
        remember_model(ev, st)
        c, S, miss, ttl, model = estimate(s, st)
        last, est = st.get('prev_last'), True
    pause = (now - (last or now)) / 60
    H = s['handoff_tokens']
    runs_here = True                                # the prompt is never stopped: this turn runs in this session
    hout = out_rate(model, s, c) if runs_here else None
    stay, fresh = costs(c, S, H, s['steps_ahead'], miss, ttl, pause, rates(model, s, c), rates(model, s, S + H),
                        s.get('price_multiplier') or 1.0, handoff_out=hout, out=out_rate(model, s, c))
    hinted = st.get('hinted_c')
    if hinted is not None and c < hinted * s['reset_ratio']: hinted = None      # compacted or cleared since
    go = c >= s['min_context_tokens'] and fresh < stay * (1 - (s.get('min_saving_pct') or 0) / 100) and (hinted is None or c >= hinted + s['remind_every_tokens'])
    line = fmt_log('run', where=where, kind='est' if est else 'measured', c=c, S=S, miss=miss, ttl=ttl, pause=pause,
                   model=model, stay=stay, fresh=fresh, unsized=st.get('unsized', 0), hint=int(go))
    if not go: return None, line
    st['hinted_c'], st['hinted_at'], st['hint_cold'] = c, now, pause > ttl
    cw, src = compact_window(model, s, env)
    msg = fmt_hint(s, where=where, est=est, c=c, S=S, H=H, miss=miss, ttl=ttl, pause=pause, model=model, stay=stay,
                   fresh=fresh, cw=cw, src=src, image_tokens=st.get('image_tokens', 0), unsized=st.get('unsized', 0),
                   payoff=payoff_steps(c, S, H, miss, ttl, pause, rates(model, s, c), rates(model, s, S + H),
                                      handoff_out=hout, out=out_rate(model, s, c)), runs_here=runs_here)
    return msg, line


DIET_RULE = DEFAULTS['diet_rule']
WORKER_NOTE = DEFAULTS['worker_note']


def diet_rule(s):
    rule = text(s, 'diet_rule', long=s['long_output_chars'], search=s['search_tool'])
    if s.get('work_dir'):
        note = text(s, 'worker_note', work=s['work_dir'])
        rule += note
        if note and text(s, 'worker_model_rule', min='', max='', default=''):
            lo, hi = worker_model_range(s)
            rule += text(s, 'worker_model_rule', min=lo, max=hi, default=s.get('worker_model_default') or 'the caller\'s model')
        if note and (s.get('worker_effort') or AGENT_EFFORT) != AGENT_EFFORT:
            rule += text(s, 'worker_effort_rule', effort=s['worker_effort'])
    return checked(s, 'output-diet rule', rule, 'diet_rule')


def diet_nudge(ev, st, s, chars):
    """One-line nudge after a big tool result, rate-limited by diet_remind_chars."""
    if not s.get('output_diet') or ev.get('tool_name') in (s.get('diet_ignore_tools') or []): return None
    if chars < s['big_tool_output_chars']: return None
    last = st.get('nudged_at_chars')
    if last is not None and st.get('chars', 0) - last < s['diet_remind_chars']: return None
    st['nudged_at_chars'] = st.get('chars', 0)
    return fmt_nudge(s, ev.get('tool_name'), chars)


ANSI = re.compile(r'\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07')
DIGITS = re.compile(r'\d+')


def trim_skipped(cmd, s):
    """True when the last part of a Bash command reads a file on purpose (cat, sed -n, head ...)."""
    words = re.split(r'&&|\|\||;|\n', cmd or '')[-1].split('|')[0].split()
    while words and re.match(r'^[A-Za-z_][A-Za-z0-9_]*=', words[0]): words = words[1:]
    return bool(words) and os.path.basename(words[0]) in (s.get('trim_skip_commands') or [])


def fmt_trimmed(t, keep, s, path):
    """What Claude sees of one long stream: runs of near-identical lines collapsed, the first and last `keep`
    characters, and between them the marker plus up to trim_signal_lines error-like lines with their line numbers."""
    lines = [(i + 1, ln.rsplit('\r', 1)[-1]) for i, ln in enumerate(ANSI.sub('', t).split('\n'))]
    k = int(s.get('trim_collapse_min') or 0)
    if k > 1:
        out, i = [], 0
        while i < len(lines):
            j, key = i, DIGITS.sub('#', lines[i][1].strip())
            while j + 1 < len(lines) and DIGITS.sub('#', lines[j + 1][1].strip()) == key: j += 1
            n = j - i + 1
            if n >= k and key: out.append((lines[i][0], f'{lines[i][1]}  (x{n} similar lines, last: {lines[j][1].strip()[:200]})'))
            else: out.extend(lines[i:j + 1])
            i = j + 1
        lines = out
    c = '\n'.join(x for _, x in lines)
    if len(c) <= 2 * keep: return c + '\n' + fmt_trim_marker(s, len(t) - len(c), len(t), path)
    head, tail = c[:keep], c[-keep:]
    lo, hi = head.count('\n') + 1, len(lines) - tail.count('\n') - 1
    n_sig = int(s.get('trim_signal_lines') or 0)
    sig = []
    if n_sig > 0 and lo < hi:
        rx = re.compile(s.get('trim_signal_pattern') or '$^', re.I)
        sig = [f'{n}: {x[:300]}' for n, x in lines[lo:hi] if rx.search(x)]
        if len(sig) > n_sig: sig = sig[:n_sig // 2] + ['…'] + sig[-(n_sig - n_sig // 2):]
    mid = fmt_trim_marker(s, len(t) - 2 * keep, len(t), path)
    if sig: mid += '\n' + s.get('trim_signal_header', '') + '\n' + '\n'.join(sig)
    return head + '\n' + mid + '\n' + tail


def trim_output(ev, st, s, sid):
    """Bash result above trim_min_chars: save it whole to a file and return the shortened output Claude
    should see instead (PostToolUse updatedToolOutput), or None."""
    r = ev.get('tool_response')
    if not s.get('trim_big_output') or ev.get('tool_name') != 'Bash' or not isinstance(r, dict): return None
    out, err = r.get('stdout'), r.get('stderr') or ''
    if not isinstance(out, str) or not isinstance(err, str) or r.get('isImage'): return None
    if r.get('persistedOutputPath'): return None    # Claude Code already saved it whole and shows a short preview
    n = len(out) + len(err)
    if n <= (s.get('trim_min_chars') or s['big_tool_output_chars']): return None
    if trim_skipped((ev.get('tool_input') or {}).get('command'), s): return None
    half = max(0, int(s.get('trim_keep_chars') or s['long_output_chars'] // 2))
    if len(out) <= 2 * half and len(err) <= 2 * half: return None
    d = os.path.expanduser(s.get('output_dir') or os.path.join(state_dir(s), 'out'))
    os.makedirs(d, exist_ok=True)
    st['trimmed'] = st.get('trimmed', 0) + 1
    safe = ''.join(ch for ch in str(sid) if ch.isalnum() or ch in '-_')[:64] or 'session'
    path = os.path.join(d, f'{safe}-{st["trimmed"]}.txt')
    with open(path, 'w', encoding='utf-8') as f:
        f.write(out + ('\n--- stderr ---\n' + err if err else ''))
    new = dict(r, stdout=fmt_trimmed(out, half, s, path) if len(out) > 2 * half else out,
               stderr=fmt_trimmed(err, half, s, path) if len(err) > 2 * half else err)
    ledger_add(s, 'trim', n - len(new['stdout']) - len(new['stderr']))
    return new


LEDGER = {}   # sid and transcript of the running hook, for ledger rows written from emit()


def ledger_path(s):
    return os.path.join(state_dir(s), 'ledger.sqlite')


def ledger_add(s, kind, chars):
    """One row in <state_dir>/ledger.sqlite (setting ledger): 'trim' = characters a trim kept out of the
    context, 'added' = characters of cache-cliff's own text the model reads. Never raises."""
    if not s.get('ledger') or not chars or not LEDGER.get('sid'): return
    try:
        os.makedirs(state_dir(s), exist_ok=True)
        con = sqlite3.connect(ledger_path(s), timeout=1)
        try:
            con.execute('CREATE TABLE IF NOT EXISTS events (ts REAL, sid TEXT, transcript TEXT, kind TEXT, chars INTEGER)')
            con.execute('INSERT INTO events VALUES (?, ?, ?, ?, ?)',
                        (time.time(), str(LEDGER['sid']), LEDGER.get('transcript') or '', kind, int(chars)))
            con.commit()
        finally: con.close()
    except (sqlite3.Error, OSError, ValueError): pass


def model_text_chars(out):
    """Characters of a hook output that reach the model (not systemMessage, which only the user sees)."""
    h = out.get('hookSpecificOutput') or {}
    return sum(len(str(x or '')) for x in (h.get('additionalContext'), h.get('permissionDecisionReason'),
                                            out.get('reason') if out.get('decision') == 'block' else None))


def main_calls(path):
    """[(epoch, model, segment)] of the main conversation's model calls; segment grows at each compaction."""
    calls, seen, seg = [], set(), 0
    with open(path, encoding='utf-8', errors='ignore') as f:
        for line in f:
            try: d = json.loads(line)
            except ValueError: continue
            if d.get('isSidechain'): continue
            if d.get('type') == 'system' and d.get('subtype') == 'compact_boundary':
                seg += 1; continue
            m = d.get('message') or {}
            at = _ts(d.get('timestamp'))
            key = m.get('id') or d.get('uuid')
            if d.get('type') != 'assistant' or not m.get('usage') or at is None or key in seen: continue
            seen.add(key); calls.append((at, m.get('model') or '', seg))
    return calls


def gain(s, since=0):
    """Sums from the ledger: {'trims', 'trim_chars', 'saved', 'texts', 'text_chars', 'cost', 'sessions', 'no_transcript'}.
    A row's cost weight = tokens * (5-minute write + cache read * later main-chain calls before the next compaction)."""
    d = dict(trims=0, trim_chars=0, saved=0.0, texts=0, text_chars=0, cost=0.0, sessions=0, no_transcript=0, first=None)
    try:
        con = sqlite3.connect(ledger_path(s), timeout=1)
        try: rows = con.execute('SELECT ts, sid, transcript, kind, chars FROM events WHERE ts >= ? ORDER BY ts', (since,)).fetchall()
        finally: con.close()
    except sqlite3.Error: return d
    by = {}
    for r in rows: by.setdefault(r[2] or r[1], []).append(r)
    cpt = s.get('chars_per_token') or DEFAULTS['chars_per_token']
    for tr, rs in by.items():
        d['sessions'] += 1
        try: calls = main_calls(os.path.expanduser(tr)) if tr else []
        except OSError: calls = []
        if not calls: d['no_transcript'] += 1
        times = [c[0] for c in calls]
        for ts, _, _, kind, chars in rs:
            d['first'] = ts if d['first'] is None else min(d['first'], ts)
            i = bisect.bisect_right(times, ts)
            seg = calls[i][2] if i < len(calls) else None
            steps = sum(1 for c in calls[i:] if c[2] == seg)
            model = next((c[1] for c in calls[i:] if c[1] in PRICES or c[1] in (s.get('prices') or {})), s['default_model'])
            r = rates(model, s)
            usd = chars / cpt * (r[1] + steps * r[3]) / 1e6 * (s.get('price_multiplier') or 1.0)
            if kind == 'trim': d['trims'] += 1; d['trim_chars'] += chars; d['saved'] += usd
            else: d['texts'] += 1; d['text_chars'] += chars; d['cost'] += usd
    return d


def fmt_gain(s, d):
    """Report for /cache-cliff:gain (setting gain_texts)."""
    t = dict(DEFAULTS['gain_texts'], **(s.get('gain_texts') or {}))
    if not d['sessions']: return checked(s, 'gain report', t['empty'].format(path=ledger_path(s)), 'gain_texts')
    net = d['saved'] - d['cost']
    loc = ''
    if s.get('local_per_usd') and s.get('local_currency'):
        loc = t['local'].format(sum=f'{abs(net) * s["local_per_usd"]:,.2f}', currency=s['local_currency'])
    lines = [t['head'].format(sessions=d['sessions'], since=time.strftime('%Y-%m-%d', time.localtime(d['first']))),
             t['trims'].format(n=d['trims'], chars=f'{d["trim_chars"]:,}', usd=fmt_money(d['saved'], s)),
             t['texts'].format(n=d['texts'], chars=f'{d["text_chars"]:,}', usd=fmt_money(d['cost'], s)),
             (t['paid_off'] if net >= 0 else t['cost_more']).format(usd=fmt_money(abs(net), s), local=loc)]
    if d['no_transcript']: lines.append(t['no_transcript'].format(n=d['no_transcript']))
    return checked(s, 'gain report', '\n'.join(lines + [t['note']]), 'gain_texts')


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


def compacted_label(s, st):
    """Time of the last compaction while your first compacted_label_turns messages after it get a stats line
    (the default label shows no time: the chat already shows when each message was sent)."""
    at, n = st.get('compacted_at'), st.get('since_compact') or 0
    return clock(s, at) if at and 0 < n <= int(s.get('compacted_label_turns') or 0) else ''


def human_prompt(prompt):
    """False for a Projects wake that is not a person's message (GitHub event, scheduled check, session report).
    A thread's first turn (wake reason="spawn", the coordinator's task with the person's messages) counts as one:
    its reply goes to the person (14.12: the first replies of new threads had no stats line)."""
    if not (isinstance(prompt, str) and '<wake' in prompt): return True
    return 'from="human"' in prompt or 'reason="spawn"' in prompt


def stats_line(ev, s, st, now=None, env=os.environ, in_reply=False):
    """One line after each reply: context vs the compaction point and window, cache expiry time, this turn's and
    the session's cost at list prices (subagents included), and the two sums for the next steps.
    in_reply: the line is made at the prompt but read after the reply, minutes later (Projects, 14.12: made 14:35
    as "cache till 14:40", read 14:47). Each call in the reply renews the cache, so prompt time + TTL is the earliest
    expiry: with a 1-hour TTL it shows that time as "or later"; with a 5-minute TTL, which usually runs out before
    the person reads the line, it shows the TTL and prices the next steps with a cold first step."""
    now = now or time.time()
    path = ev.get('transcript_path') or ''
    if not s.get('stats_line'): return None
    calls, last = read_usage(path) if path and os.path.exists(path) else ([], None)
    if not calls: return estimated_stats_line(ev, s, st, now, env, in_reply)
    c, S, miss, ttl, model = measure(calls, s)
    every = all_calls(path)
    costs_ = [call_cost(m, u, s) for _, m, u in every]
    turn_at = st.get('turn_at') or 0
    runs = subagents(path, s, since=turn_at)
    unpriced = sum(1 for x in costs_ if x is None) + sum(1 for r in runs if r[1] is None)
    win = window(model, s)
    cw, src = compact_window(model, s, env)
    turn = sum(x for (at, _, _), x in zip(every, costs_) if at >= turn_at and x is not None) + sum(r[3] for r in runs)
    total = sum(x for x in costs_ if x is not None) + sum(r[1] for r in runs if r[1] is not None)
    kinds = {}
    for r in runs: kinds[r[0]] = kinds.get(r[0], 0) + 1
    d = dict(c=c, cw=cw, src=src, win=win, turn=turn, total=total, unpriced=unpriced, runs=len(runs),
             kinds=sorted(kinds.items(), key=lambda x: -x[1]), runs_usd=sum(r[1] for r in runs if r[1] is not None),
             until=clock(s, (last or now) + ttl * 60),
             warm=(now - (last or now)) / 60 <= ttl, stay=None, fresh=None, compacted=compacted_label(s, st),
             ttl=ttl, in_reply=in_reply, **session_counts(st))
    if miss is not None:
        d['stay'], d['fresh'] = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, reply_pause(ttl, in_reply), rates(model, s, c),
                                      rates(model, s, S + s['handoff_tokens']), s.get('price_multiplier') or 1.0, out=out_rate(model, s, c))
    return fmt_stats(s, d)

def reply_pause(ttl, in_reply):
    """Pause assumed before the next step: past a short TTL for a line read after the reply, else none."""
    return ttl + 1 if in_reply and ttl < 60 else 0


def estimated_stats_line(ev, s, st, now, env=os.environ, in_reply=False):
    """Stats line without a transcript (Claude Projects threads): context and next-steps sums from the same
    estimate as the hint (estimate_without_transcript), marked as an estimate; no turn or session cost."""
    if not s.get('estimate_without_transcript') or not s.get('chars_per_token'): return None
    if not st.get('chars') and not st.get('image_tokens'): return None
    c, S, miss, ttl, model = estimate(s, st)
    cw, src = compact_window(model, s, env)
    last = st.get('last') or now
    d = dict(c=c, cw=cw, src=src, win=window(model, s), turn=None, total=None, unpriced=0, runs=0, kinds=[], runs_usd=0,
             until=clock(s, last + ttl * 60),
             warm=(now - last) / 60 <= ttl, est=True, pending=model == 'unknown', compacted=compacted_label(s, st),
             ttl=ttl, in_reply=in_reply, **session_counts(st))
    if d['pending']: return fmt_stats(s, d)     # no model named yet (first prompt): no prices rather than wrong ones
    d['stay'], d['fresh'] = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, reply_pause(ttl, in_reply),
                                  rates(model, s, c), rates(model, s, S + s['handoff_tokens']), s.get('price_multiplier') or 1.0, out=out_rate(model, s, c))
    return fmt_stats(s, d)


def statusline(ev, s):
    """One line for Claude Code's status line: context vs window, cache state, and the two sums."""
    path = ev.get('transcript_path') or ''
    calls, last = (read_usage(path) if path and os.path.exists(path) else ([], None))
    if not calls: return fmt_status(s, None)
    c, S, miss, ttl, model = measure(calls, s)
    win = (ev.get('context_window') or {}).get('context_window_size') or window(model, s)
    cw, src = compact_window(model, s)
    pause = (time.time() - (last or time.time())) / 60
    d = dict(c=c, cw=cw, win=win, cache=cache_state(pause, ttl, s), have=len(calls), need=s['miss_rate_min_calls'], stay=None)
    if miss is not None:
        d['stay'], d['fresh'] = costs(c, S, s['handoff_tokens'], s['steps_ahead'], miss, ttl, pause, rates(model, s, c),
                                      rates(model, s, S + s['handoff_tokens']), s.get('price_multiplier') or 1.0, out=out_rate(model, s, c))
    return fmt_status(s, d)

def main():
    try:
        global STATE_DIR
        mode = sys.argv[1] if len(sys.argv) > 1 else 'prompt'
        STATE_DIR = state_dir(load_settings())
        if mode == 'handoff-prompt':            # for the /cache-cliff:handoff skill; no stdin; argv[2] = session id
            s = load_settings()
            hsid = sys.argv[2] if len(sys.argv) > 2 else ''
            hst = load_state(hsid) if hsid else {}
            msg = checked(s, 'handoff instruction', handoff_prompt(s, hsid, state=hst), 'handoff_prompt')
            if hsid: save_state(hsid, hst)
            print(msg)
            return
        if mode == 'schema':                    # writes schemas/cache-cliff.schema.json
            print(json.dumps(config_schema(), indent=2, ensure_ascii=False))
            return
        if mode == 'gain':                      # for the /cache-cliff:gain skill; no stdin; argv[2] = days (optional)
            s = load_settings()
            days = float(sys.argv[2]) if len(sys.argv) > 2 else 0
            print(fmt_gain(s, gain(s, time.time() - days * 86400 if days > 0 else 0)))
            return
        if mode == 'settings':                  # for the /cache-cliff:settings skill; no stdin
            print(checked(load_settings(), 'settings report', fmt_settings_report(), '(code)', shows_templates=True))
            return
        ev = json.load(sys.stdin)
        sid = ev.get('session_id') or ev.get('transcript_path') or 'default'
        LEDGER.update(sid=sid, transcript=ev.get('transcript_path') or '')
        st = load_state(sid)
        now = time.time()
        if mode in ('start', 'reset', 'compacted'):   # SessionStart (new, resumed, compacted, cleared); PostCompact
            if mode == 'compacted':             # PostCompact: the summary is the new conversation; count it exactly
                st = {'last': now, 'compacted_at': now, 'model': st.get('model'), 'summary': True}
                tally(st, measure_size(ev.get('compact_summary'), load_settings()), now)
                save_state(sid, st)
                return
            elif ev.get('source') == 'compact' and st.get('summary') and now - (st.get('compacted_at') or 0) < 600:
                pass                            # PostCompact already restarted the count with the summary in it
            elif ev.get('source') in ('compact', 'clear') or mode == 'reset':
                kept = {'compacted_at': now, 'model': st.get('model')} if ev.get('source') == 'compact' else {}
                st = {'last': now, **kept}      # context is small again: restart the count and the hint
            save_state(sid, st)
            s = load_settings()
            out = {}
            if CONFIG_ERRORS: out['systemMessage'] = checked(s, 'settings check', text(
                s, 'config_error_text', errors='; '.join(CONFIG_ERRORS)), 'config_error_text')
            if s.get('output_diet'):
                out['hookSpecificOutput'] = {'hookEventName': 'SessionStart', 'additionalContext': diet_rule(s)}
            if out: emit('SessionStart', out, s)
            return
        if mode == 'worker-start':              # SubagentStart, matcher ^cache-cliff:clean-worker$
            s = load_settings()
            ctx_ = worker_start(ev, s, st, now)
            save_state(sid, st)
            emit('SubagentStart', {'hookSpecificOutput': {'hookEventName': 'SubagentStart', 'additionalContext': ctx_}}, s)
            return
        if mode == 'agent':                     # PreToolUse, matcher Agent|Task: clean-worker model range
            s = load_settings()
            upd, asked, used = worker_model(ev, s)
            if asked is None: return
            if s.get('log_file'):
                lo, hi = worker_model_range(s)
                try:
                    with open(os.path.expanduser(s['log_file']), 'a', encoding='utf-8') as f:
                        f.write(fmt_log_line(fmt_log('worker_model', asked=asked or '-', used=used or '-', lo=lo, hi=hi)) + '\n')
                except OSError: pass
            out = worker_model_verdict(upd, asked, used, s, st) or worker_effort_verdict(ev, s, st)
            save_state(sid, st)
            if out: emit('PreToolUse', out, s)
            return
        if mode == 'worker-bash':               # PreToolUse, matcher Bash: clean-worker Bash policy
            s = load_settings()
            out = worker_bash_verdict(ev, s)
            if out: emit('PreToolUse', out, s)
            return
        if mode == 'handback':                  # PreToolUse, matcher SubagentHandback
            s = load_settings()
            out = check_handback(ev, s, st)
            save_state(sid, st)
            if out: emit('PreToolUse', out, s)
            return
        if mode == 'worker-stop':               # SubagentStop, matcher ^cache-cliff:clean-worker$
            s = load_settings()
            out = check_worker_stop(ev, s, st)
            save_state(sid, st)
            if out: emit('SubagentStop', out, s)
            return
        if mode == 'statusline':                # Claude Code status line: read-only, prints one line
            print(statusline(ev, load_settings()))
            return
        if mode == 'tool':
            s = load_settings()
            remember_model(ev, st)
            verdict = check_written(ev, s, st)
            if verdict:
                save_state(sid, st)
                emit('PostToolUse', verdict, s)
                return
            trimmed = trim_output(ev, st, s, sid)
            if trimmed is not None:                 # Claude sees the shortened output; count what it sees
                ev = dict(ev, tool_response=trimmed)
                count_file(st)
            elif isinstance(ev.get('tool_response'), dict) and ev['tool_response'].get('persistedOutputPath'):
                count_file(st)                      # Claude Code saved this one to a file itself
            agent = ev.get('tool_name') in ('Agent', 'Task')
            if agent:                               # the model the call ran with (after the clean-worker range check)
                ti = ev.get('tool_input') if isinstance(ev.get('tool_input'), dict) else {}
                fam = model_family(ti.get('model')) or model_family(worker_model(ev, s)[2]) or 'agent'   # clean-worker: its default
                count_agent(st, fam)
            update = ''
            if st.get('reply_line') and (agent or trimmed is not None or (isinstance(ev.get('tool_response'), dict) and ev['tool_response'].get('persistedOutputPath'))):
                sl = stats_line(ev, s, st, now, in_reply=True)
                if sl: update = checked(s, 'stats in reply', text(s, 'stats_in_reply_update_text', line=sl), 'stats_in_reply_update_text', one_line=True)
            m_in, m_out = measure_size(ev.get('tool_input'), s), measure_size(ev.get('tool_response'), s)
            if ev.get('tool_name') in (s.get('echo_tools') or []): m_out = (0, 0, 0)[:len(m_out)]   # Claude sees a short confirmation
            tally(st, tuple(a + b for a, b in zip(m_in, m_out)), now)
            nudge = None if trimmed is not None else diet_nudge(ev, st, s, m_out[0])   # text only, never images
            save_state(sid, st)
            if trimmed is not None:
                out = {'hookEventName': 'PostToolUse', 'updatedToolOutput': trimmed}
                if update: out['additionalContext'] = update
                emit('PostToolUse', {'hookSpecificOutput': out}, s)
                return
            ctx_ = ' '.join(x for x in (nudge, update) if x)
            if ctx_:
                emit('PostToolUse', {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': ctx_}}, s)
            return
        if mode == 'stop':
            s = load_settings()
            tally(st, measure_size(ev.get('last_assistant_message'), s), now)
            remember_model(ev, st)
            verdict = check_handoff_stop(ev, s, st)
            save_state(sid, st)
            if verdict and verdict.get('decision') == 'block':
                emit('Stop', verdict, s)
                return
            line = stats_line(ev, s, st, now)
            if verdict: line = verdict['systemMessage'] + ('\n' + line if line else '')
            if line: emit('Stop', {'systemMessage': line}, s)
            return
        s = load_settings()
        st['prev_last'] = st.get('last')
        st['turn_at'] = now                     # this turn's calls are the ones after this moment
        st['turn_agents'], st['turn_trims'], st['reply_line'] = [], 0, False
        tally(st, measure_size(ev.get('prompt'), s), now)
        if st.get('compacted_at') and human_prompt(ev.get('prompt')): st['since_compact'] = (st.get('since_compact') or 0) + 1
        st.pop('blocked_hash', None)                # left by strict mode before 0.2.9
        msg, line = decide(ev, s, now=now, state=st)
        save_state(sid, st)
        if s.get('log_file'):
            try:
                with open(os.path.expanduser(s['log_file']), 'a', encoding='utf-8') as f:
                    f.write(fmt_log_line(line) + '\n')
            except OSError: pass
        extra = ''
        if stats_in_reply(s, ev.get('prompt')):
            sl = stats_line(ev, s, st, now, in_reply=True)
            if sl:
                extra = checked(s, 'stats in reply', text(s, 'stats_in_reply_text', line=sl), 'stats_in_reply_text', one_line=True)
                st['reply_line'] = True
                save_state(sid, st)
        if not msg:
            if extra: emit('UserPromptSubmit', {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'additionalContext': extra}}, s)
            return
        show = s['show_to']
        if show not in ('user', 'model', 'both'): show = 'model' if surface(s) == 'project' else 'both'
        out = {}
        if show in ('user', 'both'): out['systemMessage'] = msg
        if show in ('model', 'both'):
            out['hookSpecificOutput'] = {'hookEventName': 'UserPromptSubmit', 'additionalContext': msg + ('\n\n' + extra if extra else '')}
        elif extra:
            out['hookSpecificOutput'] = {'hookEventName': 'UserPromptSubmit', 'additionalContext': extra}
        emit('UserPromptSubmit', out, s)
    except Exception:
        pass   # a hint is never worth a broken prompt


if __name__ == '__main__':
    main()
