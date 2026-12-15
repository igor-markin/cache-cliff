# How cache-cliff works: every formula and its source

All code is in `scripts/cache_cliff.py`. Every number is one of three things:
- a setting (in `code` below);
- documented by Anthropic (linked);
- measured from your own session's transcript.

Measurements and live checks are in [evidence.md](evidence.md).

## Hooks

The plugin uses eight hook events (`hooks/hooks.json`):

| Hook | What cache-cliff does |
|---|---|
| `SessionStart` | Adds the output-diet rule to Claude's context; restarts the count after compact or clear |
| `UserPromptSubmit` | Break-even hint (never blocks the prompt); in Projects, the stats line for the reply (`stats_in_reply`) |
| `PostToolUse` | Counts output; nudges after big output; trims big Bash output (`trim_big_output`); counts Agent calls for the stats line; checks handoff and clean-worker files after each write |
| `Stop` | Prints the stats line (`stats_line`); checks the `/cache-cliff:handoff` reply (`decision: block` sends Claude back to fix it) |
| `PostCompact` | Restarts the estimate from the compaction summary (`compact_summary`) |
| `SubagentStart` (`cache-cliff:clean-worker`) | Creates the clean-worker result file and tells the agent its path |
| `SubagentStop` (`cache-cliff:clean-worker`) | Checks the clean-worker reply |
| `PreToolUse` | `Agent\|Task`: keeps the clean-worker model in range; `SubagentHandback`: checks the clean-worker reply; `Bash`: denies Bash inside clean-worker unless `worker_bash` is on |

Hook semantics are in the [hooks reference](https://code.claude.com/docs/en/hooks).

## Measured from the transcript

A transcript entry is one line of `~/.claude/projects/<project>/<session>.jsonl`. Model calls with the same message id are merged.

| Symbol | Formula |
|---|---|
| `ctx(call)` | `input_tokens + cache_read_input_tokens + cache_creation_input_tokens` |
| `C` | `ctx` of the last model call since the last compaction |
| `S` | `ctx` of the first model call since the last compaction, or `fresh_start_tokens` |
| `miss` | `mean cache writes per warm step ÷ C`: the share of today's context written per step. Warm steps are calls 2…n that came within `ttl` of the previous call, the latest 20 of them; re-writes after an idle gap are left out (they are priced as the first step). No hint before `miss_rate_min_calls` calls. Override with `miss_rate` |
| `D` | `miss · C`: tokens written per step. Writes are new content (tool results, replies), so `D` is the same in a fresh session; the context grows by `D` each step on both sides |
| `ttl` | 60 min if any call wrote 1-hour cache (`ephemeral_1h_input_tokens > 0`), else 5 min, the documented default ([prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)). Override with `cache_ttl_minutes` |
| `idle` | minutes from the last model call of the main conversation to now |

## Break-even

Prices per model come from the [pricing page](https://platform.claude.com/docs/en/about-claude/pricing): `input`, `w5`, `w1`, `hit`, `output` per million tokens. Haiku 5.5 is priced by prompt-length tier: "a request whose prompt is over 100,000 tokens pays higher prices".

```text
r     = hit / input
w     = (w1 if ttl ≥ 60 else w5) / input
D     = miss · C
side(x, n, cold) = Σ k=0…n−1 of ((x + k·D)·r + D·w), with the first step (x + D)·w when cold
handoff(cold)    = C · (w if cold else r) · input(C) + H · output(C)     the turn that writes the handoff, in this session

The hint: this turn runs in this session either way, so its cost (a cold re-write included)
is on neither side; both count the N steps after it, and the handoff turn after it reads C warm:
stay  = side(C, N, warm) · input(C) · price_multiplier / 1e6
fresh = (handoff(warm) + side(S + H, N, cold) · input(S + H)) · price_multiplier / 1e6

hint  = C ≥ min_context_tokens  and  fresh < stay · (1 − min_saving_pct / 100)
        and  (no earlier hint or C ≥ last + remind_every_tokens)

The stats line's next sums ("what if I start fresh before my next prompt"): the handoff turn is cold or warm:
stay  = side(C, N, idle > ttl) · input(C) · price_multiplier / 1e6
fresh = (handoff(idle > ttl) + side(S + H, N, cold) · input(S + H)) · price_multiplier / 1e6
```

`idle` is the time since the last model call of the main conversation. An expired cache is re-written on both sides (by this turn, or by the handoff turn), so on its own it no longer makes a fresh session look cheaper.

- `N` = `steps_ahead`, `H` = `handoff_tokens`.
- `input(x)` is the input price at the tier for a prompt of `x` tokens.
- The hint resets when `C < reset_ratio · C_at_last_hint`, which means the context was compacted or cleared.

On a hint, the hint is shown and the message goes on. The hook never blocks a prompt.

## Compaction point and window

```text
window  = context_windows[model] or the models overview value (1,000,000 for current models)
window  = 200,000                                          if CLAUDE_CODE_DISABLE_1M_CONTEXT=1 and window ≥ 1,000,000
compact = compact_window                                   if set
        else window                                        if DISABLE_AUTO_COMPACT / DISABLE_COMPACT / autoCompactEnabled=false
        else CLAUDE_CODE_AUTO_COMPACT_WINDOW               (environment, then settings env)
        else modelSettings[model].autoCompactWindow, then autoCompactWindow
             (.claude/settings.local.json, .claude/settings.json, ~/.claude/settings.json)
        else 200,000                                       if CLAUDE_CODE_DISABLE_1M_CONTEXT=1
        else 400,000                                       ("auto" on current 1M models)
compact = min(compact, window)
compact = min(compact, (compact − 20,000) · pct / 100)     with CLAUDE_AUTOCOMPACT_PCT_OVERRIDE = pct (1 to 99),
                                                           not for compact_window or auto-compact off
```

Sources:
- [models overview](https://platform.claude.com/docs/en/about-claude/models/overview): window sizes.
- [model config](https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model): "On `auto` at 400K, compaction runs at about 367K tokens".
- [changelog 2.1.334](https://code.claude.com/docs/en/changelog): "Changed auto-compact's per-model auto setting to near 400K on most current 1M models".
- [settings reference](https://code.claude.com/docs/en/settings-reference#autocompactwindow): `autoCompactWindow`.

Not visible to the plugin:
- a size saved only to your claude.ai account;
- the `--autocompact` flag and managed settings;
- the "later in some cases" extension past 400K.

## Images

```text
fits(a, b) = ⌈a/p⌉·p ≤ image_max_edge  and  ⌈b/p⌉·p ≤ image_max_edge  and  ⌈a/p⌉·⌈b/p⌉ ≤ image_max_visual_tokens
(w', h') = (w, h) if fits(w, h), else the largest width w' (binary search) with h' = round(w' · h / w) that fits
tokens = ⌈w' / p⌉ × ⌈h' / p⌉,   p = image_patch_px (28)
```

- Sources: [vision](https://platform.claude.com/docs/en/build-with-claude/vision) and the [reference resize code](https://platform.claude.com/docs/en/build-with-claude/vision-coordinates#resize-your-image-before-uploading).
- Measured 2026-12-14: 1024×1024 = 1,368 tokens over a 28×28 control, an exact match.

## Cost of a call (stats line)

```text
usd(call) = ( input_tokens · input
            + ephemeral_5m_input_tokens · w5
            + ephemeral_1h_input_tokens · w1
            + cache_read_input_tokens · hit
            + output_tokens · output ) · price_multiplier / 1e6
```

- All prices are at the tier of that call's own prompt `ctx(call)`.
- If a call has no 5m/1h split, its `cache_creation_input_tokens` are priced as 5m writes.
- Calls of a model without a list price are counted and named, never guessed.

```text
this turn = Σ usd(main calls after your last prompt) + Σ usd(subagent calls after it)
session   = Σ usd(all main calls, every compaction segment) + Σ usd(all subagent calls)
subagents = runs in <session>/subagents/agent-*.jsonl, type from agent-*.meta.json "agentType"
```

The line is the Stop hook's `systemMessage`, "Warning message shown to the user". Claude does not see it.

## Output diet

```text
rule (SessionStart): answers or output longer than long_output_chars → a file, plus a summary and the path in chat
nudge (PostToolUse): one tool result > big_tool_output_chars text characters; again only after diet_remind_chars more
trim (PostToolUse, Bash, trim_big_output, on by default): stdout + stderr > trim_min_chars,
       no persistedOutputPath, last command part not in trim_skip_commands → save the whole output to output_dir;
       Claude sees the first and last long_output_chars / 2 characters of each stream, error-like middle
       lines (trim_signal_lines) with line numbers, similar-line runs collapsed, plus the path
```

- The trim ("smart trim"): ANSI codes and `\r` progress lines are removed first. A trimmed Bash result is not nudged afterwards (Claude no longer sees it whole). Measured: [evidence.md](evidence.md#bash-trim). What it saved: `/cache-cliff:gain` (see Ledger and gain below).
- Claude Code itself saves Bash output past ~30,000 characters and shows a 2,000-character preview ([output limits](https://code.claude.com/docs/en/tools-reference#output-limits)). Trimming covers the range between `trim_min_chars` and that limit.
- The thresholds are in characters. Characters per token depend on the language; see [evidence.md](evidence.md#languages).

## Ledger and gain

With `ledger` on (default), every Bash trim and every text cache-cliff gives the model (hint, nudge, rule, validator messages) adds one row to `<state_dir>/ledger.sqlite`: time, session id, transcript path, kind (`trim` or `added`) and a character count. No command output and no prompt text is stored. Format: [formats.md](formats.md).

`/cache-cliff:gain [days]` (`skills/gain/SKILL.md`, `cache_cliff.py gain`) sums the rows when you run it:

```text
usd(row) = chars / chars_per_token · (w5 + hit · later_calls) · price_multiplier / 1e6
net      = Σ usd(trim rows) − Σ usd(added rows)         "cache-cliff paid off by $X" (or "cost $X more")
```

- `later_calls` are the main-conversation model calls after the row, up to the next compaction, in the row's transcript; the model is the first priced one among them (else `default_model`).
- A row with no readable transcript is priced with no later calls and counted in the report's `no_transcript` line.
- With `local_currency` and `local_per_usd` set, the net sum is also shown in that currency.
- Not counted: model output, what a trimmed result would have cost to read in full if Claude had needed it, and files Claude re-reads from a saved output.

## Handoff and advice

- `advice_cli` and `advice_project` are the last sentence of the hint for each surface.
- `/cache-cliff:handoff` (`skills/handoff/SKILL.md`) runs `cache_cliff.py handoff-prompt <session id>`. That command:
  - creates a new file from the handoff template, named by `handoff_file` and never overwriting an existing one;
  - fills in its frontmatter with measured values;
  - prints `handoff_prompt`.
- Claude fills in the sections. The plugin checks the file after every edit and, once it is valid, copies it to `handoff_latest`. Format and rules: [formats.md](formats.md#handoff-file).
- After that: `/clear` and paste it, or start a new thread with it.
- The skill's command reads `cache-cliff.json` files and `CACHE_CLIFF_*` variables. Plugin options set in `/plugin` (**Configure options**) are read from `pluginConfigs` in `~/.claude/settings.json`.

## Strict files and outputs

Every output has one formatter and one format, checked before it is emitted; see [formats.md](formats.md). The handoff, the clean-worker result file and the clean-worker reply are checked by validators:

| Hook | Check |
|---|---|
| PostToolUse on Write, Edit, MultiEdit | a file whose frontmatter has `cache_cliff_handoff` or `cache_cliff_result` → `validate_doc`; on problems, `decision: block` with the list ([PostToolUse decision control](https://code.claude.com/docs/en/hooks#posttooluse-decision-control): "adds the `reason` next to the tool result") |
| SubagentStart `^cache-cliff:clean-worker$` | create the result file from the template, tell the agent its path |
| SubagentStop `^cache-cliff:clean-worker$` | `check_reply`; on problems, `decision: block` ("To keep the subagent running, return `decision: \"block\"` with a `reason` field", [SubagentStop](https://code.claude.com/docs/en/hooks#subagentstop)) |

After `validate_retries` attempts, the user is told instead.

## Settings commands

- `/cache-cliff:settings` runs `cache_cliff.py settings`. It prints every setting with its value and source.
- Sources, highest priority first:
  1. `CACHE_CLIFF_<NAME>` environment variables;
  2. plugin options, read from `CLAUDE_PLUGIN_OPTION_<NAME>` in hooks or from `pluginConfigs["cache-cliff@cache-cliff"].options` in `~/.claude/settings.json` ([settings reference](https://code.claude.com/docs/en/settings-reference#pluginconfigs));
  3. `<project>/.claude/cache-cliff.json`;
  4. `~/.claude/cache-cliff.json`;
  5. the default.

## Estimate without a transcript (on by default)

```text
C_est = estimate_calibration · ((fresh_start_tokens or estimate_start_tokens) + counted_characters / chars_per_token + image_tokens)
miss  = miss_rate or estimate_miss_rate
```

- `counted_characters` are the prompts, tool inputs and outputs, and replies the hooks saw.
- TTL: `cache_ttl_minutes`, or 60 min when it is 0 (Claude Code's default for the main conversation on a subscription within plan usage).
- It is marked ESTIMATE.
- Measured accuracy is in [evidence.md](evidence.md#estimate-without-a-transcript).

## clean-worker

- `agents/clean-worker.md` has `omitClaudeMd: true` and no conversation history.
- It saves the full result in `work_dir` and returns the path and at most 5 lines.
- What it still inherits, by surface: [subagents.md](subagents.md).

## Break-even steps

The hint tells Claude after how many steps a fresh session pays off, so it can compare that with the work left. Same model as the 10-step sums (`_side`, `costs` in `scripts/cache_cliff.py`). All prices are relative to the input price of the model:

- `C`: context now; `F = S + H`: fresh-session start plus handoff tokens.
- `w`: cache write, 1.25 (5-minute TTL) or 2 (1-hour TTL); `r`: cache read: 0.05 on Opus 5.5 and Sonnet 5.5, 0.025 on Fable 5.2 and 5.1, 0.1 on Haiku 5.5 ([prompt caching pricing](https://platform.claude.com/docs/en/about-claude/pricing#prompt-caching); `PRICES` in `scripts/cache_cliff.py`).
- `D = m·C`: tokens written per step, the same on both sides; `o`: output price ÷ input price.

Both sides write `D` per step and grow by `D` per step, so each step in a fresh session saves `(C − F)·r`. The fresh session has to win back the handoff turn (`C·r + H·o`) and its own first write (`F·(w − r)`); an expired cache is re-written on both sides, so it does not change the count. A fresh session is cheaper once `n > (C·r + H·o + F·(w − r)) / ((C − F)·r)`. The plugin finds the smallest such `n` by stepping through `n = 1…100` with the same `costs()` it prints, so long-context price tiers on either side are included; past 100 the hint leaves the count out.

Example (round numbers, not a real session, Opus 5.5): `C` = 283K, `F` = 85K, `H` = 4K, 1-hour TTL (`w` = 2), `r` = 0.05, `o` = 6.25 → `n > (14.2 + 25 + 165.8) / 9.9` ≈ 20.7: a fresh session pays off from step 21.

Not included, on purpose and on both sides: model output other than the handoff (the same either way), and what a handoff loses (files re-read in the fresh session).
