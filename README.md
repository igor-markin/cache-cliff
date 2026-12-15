![cache-cliff, a Claude Code plugin: stop paying for a stale cache. 43% less per session (median) and 42% less in total after the first hint, in a replay of 1,076 real Claude Code sessions (31 got a hint)](assets/hero.webp)

[![License: Apache-2.0](https://img.shields.io/badge/license-Apache--2.0-blue.svg)](LICENSE)
[![tests](https://github.com/igor-markin/cache-cliff/actions/workflows/test.yml/badge.svg)](https://github.com/igor-markin/cache-cliff/actions/workflows/test.yml)
![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB.svg)
![Zero dependencies](https://img.shields.io/badge/dependencies-0-success.svg)
![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-D97757.svg)

**Your long Claude Code session re-reads its whole context on every step. cache-cliff tells you the moment a fresh session becomes cheaper, in dollars, measured from your own transcript.**

---

## Why

Prompt caching makes long sessions feel free. They are not:

- **Every step re-reads the whole context.** A cache hit costs 5% of the input price on Opus 5.5 and Sonnet 5.5 (2.5% on Fable 5.2 and 5.1, 10% on other models) ([pricing](https://platform.claude.com/docs/en/about-claude/pricing)). That is small per token and large per 300k tokens.
- **The cache is never hit 100%.** In one real session (Opus 5.5) we measured **1.2%** of the context re-written on each step, at **2×** the input price. Your share differs; the plugin measures it from your own session.
- **The cache expires.** After the TTL, your next prompt re-writes *everything* at 2× or 1.25× the input price ([prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)). In Claude Code the main conversation gets a 1-hour TTL on a subscription within plan usage, and 5 minutes with an API key, usage credits or a cloud provider ([Claude Code docs](https://code.claude.com/docs/en/prompt-caching#which-ttl-each-request-gets)).

**What it would have saved.** Replayed over 1,076 of the author's real Claude Code sessions on the current code (default settings, list prices, offline, no model calls), following every hint would have saved **$65.03**: **41.7%** of the spend after the first hint, in the 31 sessions that got a hint. Per session (the 11 with at least $1 after the first hint) the median is −43.3%. It would have cost more in 5 sessions ($0.20 in total), because the work ended before the fresh session paid off the handoff and its first write. Both sides count the turn that writes the handoff in the old session. This is one author's sessions, and a replay of "if the hint had been followed": it assumes the fresh session needs the same steps, so files it has to read again are not counted ([method and caveats](docs/evidence.md#savings-replay-2026-12-14-offline-no-model-calls)).

So past a certain size, the cheapest next step is to write a short handoff and start fresh. Nobody computes that point by hand. cache-cliff does it on every prompt.

## Install

Inside Claude Code (v2.1.275+), one command:

```text
/plugin install cache-cliff --marketplace igor-markin/cache-cliff
```

Or in two steps on any version:

```text
/plugin marketplace add igor-markin/cache-cliff
/plugin install cache-cliff@cache-cliff
```

That's it. No packages to install, no API keys, no network. The hooks run `python3` (3.9 or later), which must be on your PATH.

## What you see

When a fresh session would be at least 20% cheaper over the next 10 steps, you get one line. It comes again only after the context grows by another 50,000 tokens (`remind_every_tokens`):

```text
🧗 cache-cliff: The cache expired (163 min idle, TTL 60 min), so this turn re-writes it. Each step re-reads
875,810 tokens (measured from this session, cache miss 0.3%, 87.6% of 1,000,000 tokens; Claude Code compacts
at or before that point (autoCompactWindow)). Your next 10 steps after this one (setting steps_ahead) cost
$0.98 here vs $0.63 in a fresh session of 76,066 + 4,000 handoff tokens, writing the handoff here included
(Anthropic list prices, claude-sonnet-5-5). A fresh session pays off after 6 steps; if fewer steps are left,
staying here is cheaper. If the task is long: finish the current action, write a short handoff (done / left /
key files), then /clear and paste it — or /compact. The /cache-cliff:handoff command writes it for you. Short
task left? Just finish here.
```

This is the hint the current code prints for a real session (Sonnet 5.5, 2026-10-06), replayed offline. That session ran before Claude Code moved auto-compact to about 400K and grew past 800,000 tokens, so the example uses a compaction point of 1,000,000 (`autoCompactWindow`). This turn runs here anyway (it re-writes the expired cache on both sides), so the hint compares the 10 steps after it. The honest result: in that session the next 10 calls cost $4.64 either way, so following the hint saved $0 there. The plugin predicted $0.98 vs $0.63; it prices model output on neither side ([data and method](docs/evidence.md#savings-replay-2026-12-14-offline-no-model-calls)).

Every number in the hint is measured from your session, taken from Anthropic's published prices, or one of your settings. Nothing is rounded or guessed.

The hint also shows how much of the compaction point the session uses and whether the cache is still warm (minutes left of its TTL). After an idle break it tells you the cache has expired, because that turn re-writes the whole context anyway. Window sizes come from Anthropic's [models overview](https://platform.claude.com/docs/en/about-claude/models/overview) (setting `context_windows`).

**After every reply** you get one line (setting `stats_line`, on by default; illustrative numbers):

> In the Claude Code CLI it is the Stop hook's `systemMessage`. In claude.ai project threads there is no transcript, so the line is an estimate marked `ESTIMATE (no transcript)` (setting `estimate_without_transcript`). Projects does not show the Stop hook's message (measured 2026-12-14), so there Claude adds the same line to the end of its reply (`stats_in_reply`), and Projects shows it (seen live 2026-12-14) ([evidence](docs/evidence.md#stats-line)).

```text
🧗 286,884 tokens · compacts at 400,000 (auto), 72% used · window 1,000,000 · cache warm until 13:10 · this turn $0.97 · session $43.18 · subagents 3 (2 cache-cliff:clean-worker, 1 Explore) $0.21 · next 10: $0.76 here / $1.37 fresh
```

**Only you see this line. Claude does not, and it costs no tokens.** It is the Stop hook's `systemMessage`, documented as "Warning message shown to the user" ([hooks reference](https://code.claude.com/docs/en/hooks#json-output)); it is not added to Claude's context. A plugin cannot edit Claude's reply itself, so the line comes right after it.

- **Costs** come from each model call's own usage in the transcript at Anthropic list prices: this turn, the whole session, and every subagent the session ran (by type, from `<session>/subagents/`). Calls of a model without a list price are counted and named, not guessed.
- **Context** is shown against the point where Claude Code compacts and against the model's window. Since Claude Code 2.1.334 the default is "auto-compact's per-model auto setting to near 400K on most current 1M models" ([changelog](https://code.claude.com/docs/en/changelog)); "On `auto` at 400K, compaction runs at about 367K tokens" ([model config](https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model)). cache-cliff reads what you configured, in this order: its own `compact_window`; auto-compact off (`DISABLE_AUTO_COMPACT`, `DISABLE_COMPACT` or `autoCompactEnabled: false`: then the window is shown); `CLAUDE_CODE_AUTO_COMPACT_WINDOW`; `modelSettings.<model>.autoCompactWindow` and `autoCompactWindow` in `.claude/settings.local.json`, `.claude/settings.json` and `~/.claude/settings.json` (where `/autocompact` saves); then `auto`. With `CLAUDE_CODE_DISABLE_1M_CONTEXT` the window is 200K, and every value is capped there. Then it applies `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`. It does not see the `--autocompact` flag, managed settings, or a size saved only to your claude.ai account (cloud sessions): set `compact_window` there. The docs also say sessions on `auto` may run past 400K "in some cases"; the plugin cannot see that.

**Status line.** The same numbers can stay on screen all the time. Claude Code plugins cannot set the status line themselves, so add it to `~/.claude/settings.json`:

```json
"statusLine": { "type": "command", "command": "python3 ~/.claude/plugins/marketplaces/cache-cliff/scripts/cache_cliff.py statusline" }
```

It shows (illustrative numbers): `🧗 355,000 / 400,000 until compaction (89%) · window 1,000,000 · cache warm, 58 of 60 min left · next 10: $1.19 here, $0.40 fresh`. The window size comes from Claude Code's own status line data.

**The hint never blocks a message.** It is shown, your message goes on, and the turn runs in this session. A strict mode that stopped the message once was removed in 0.2.9: it saved almost nothing ([evidence](docs/evidence.md#savings-replay-2026-12-14-offline-no-model-calls)).

## Where it works

| Surface | How `C` is known | What the hint suggests |
|---|---|---|
| Claude Code (terminal, IDE) | measured from the session transcript | handoff, then `/clear` — or `/compact` |
| Claude Desktop (Code) | measured from the session transcript | handoff, then `/clear` — or `/compact` |
| Claude Projects threads (no transcript) | no transcript to measure, so the hint is an **ESTIMATE** from counted characters with a measured calibration (error median 7.5%, p90 21% on held-out Claude Code sessions; the one Projects thread checked was at least 23% low; [evidence](docs/evidence.md#estimate-without-a-transcript)). Turn it off with `estimate_without_transcript: false`. The output diet works everywhere | handoff, then continue in a **new thread** — there is no `/compact` there |

The surface is detected automatically (`surface: auto`); after an automatic compaction the count restarts. In Projects the hint goes to Claude by default (`show_to: auto`), and Claude passes it on to you in its reply. Hooks run only where Claude Code runs; plain claude.ai chats without Claude Code do not run plugins.

### Claude Projects: do I need project instructions?

No. The plugin's hooks hand Claude its rules with every message (the hint, the stats line, the output diet), so nothing has to go into the project instructions, and the plugin cannot edit them anyway. By default (`project_handoff: self`) a thread that has grown too big moves the work to a new thread by itself: it writes the handoff with `/cache-cliff:handoff`, asks the [Project coordinator](https://code.claude.com/docs/en/claude-projects) for a thread "<title>, part N" with it, tells you in one line and closes itself.

Optional: if your project has its own rules about closing threads or asking before acting, add a line so they do not conflict, for example:

```text
When cache-cliff says a fresh thread is cheaper and more than 2–3 steps are left: write the handoff with /cache-cliff:handoff, ask the coordinator for a new thread "<title>, part N" with it and my latest messages, tell me in one line with a link, and close this thread without asking.
```

If you prefer to decide yourself, set `project_handoff` to `advise` instead.

## Output diet

Most of a long session is tool output that is re-read on every step. With `output_diet` on (default), cache-cliff:

- adds one rule at session start: answers or output longer than `long_output_chars` (default 3,000) go to a file, and the chat gets a short summary and the path; long command output is read with `search_tool` (default: the Grep tool, which runs on ripgrep, or `rg`);
- after a single tool result longer than `big_tool_output_chars` (default 10,000) gives Claude a one-line nudge, at most once per `diet_remind_chars` (100,000) of tool output. A Bash result that was trimmed (below) gets no nudge, since Claude no longer sees it whole.

Note: Claude's own words cost about the same in a file as in the chat; the saving comes from shorter replies and from big tool output that never enters the context. cache-cliff shortens only Bash output (see below); other tools' output reaches Claude as is.

## Keep long results out of the context

- **Save big Bash output to a file** (`trim_big_output`, on by default). A Bash result above `trim_min_chars` (4,000) is saved whole to a file in `output_dir`. Claude sees its first and last `long_output_chars / 2` characters, up to `trim_signal_lines` (40) lines from the middle that look like errors or warnings, with their line numbers, and the file path, and reads more with ripgrep when it needs to. Runs of lines that differ only in numbers are shown once with a count. Commands that read a file on purpose (`cat`, `sed`, `head`, …: `trim_skip_commands`) are never cut. Measured on 1,093 sessions: head and tail alone kept 20% of the error-like lines of cut outputs, this keeps 85% ([evidence](docs/evidence.md#bash-trim)). This uses the documented `PostToolUse` `updatedToolOutput` ([hooks reference](https://code.claude.com/docs/en/hooks#posttooluse-decision-control)). The command still runs exactly as Claude wrote it; only what Claude sees is shortened. Only Bash, because its output shape is documented. Above about 30,000 characters Claude Code already saves the whole output to a file and shows a 2,000-character preview ([output limits](https://code.claude.com/docs/en/tools-reference#output-limits)); cache-cliff leaves those results alone, so in practice it covers results between `trim_min_chars` and that limit.
- **Clean worker agent** `cache-cliff:clean-worker`. For a self-contained task with a long result: research, a review, an analysis, a generated document. It starts with no conversation history (subagents run "in its own context window"), writes the full result to a file in `work_dir` and returns only the path and a short summary. Give it the whole task in one message. It sets `omitClaudeMd: true`, so it starts without your CLAUDE.md files, and runs at `worker_effort` (`medium` by default, the Claude Code default of the current models), so it does not inherit a higher session effort; it runs on Haiku to Opus unless you set `worker_model_max: fable`; per the [subagent docs](https://code.claude.com/docs/en/sub-agents#what-loads-at-startup) it still gets its own system prompt plus environment details, the task message, managed policy CLAUDE.md, a git status snapshot when in a repository, your MCP tools and their server instructions (seen live, see [subagents](docs/subagents.md)), and (if it can message) the roster of named agents. It never gets your conversation, output style or the skills you used. Plugin subagents load in Claude Code; claude.ai chat ignores plugin agents and hooks except in the unified Claude experience ([component support](https://claude.com/docs/plugins/platform-support#compare-component-support-by-app)).

## Where to configure

Run **`/cache-cliff:settings`** to see every setting, its current value and where that value comes from. Everything is on by default except Bash inside clean-worker (`worker_bash: false`).

Every setting has the same name everywhere. Precedence: `CACHE_CLIFF_*` environment variables, then plugin options, then `<project>/.claude/cache-cliff.json`, then `~/.claude/cache-cliff.json`.

| Where you run Claude | How to change settings | Status |
|---|---|---|
| Claude Code in a terminal or IDE | `/plugin`, open **Installed**, select cache-cliff and choose **Configure options**; or a `cache-cliff.json` file, or `CACHE_CLIFF_*` variables | checked |
| Claude Desktop, Code tab | Same files as the terminal: the Code tab reads `~/.claude`. Plugin options from Desktop's own plugin page: not checked | files checked |
| Cloud sessions and Claude project threads | Plugins come from your claude.ai account ("enable them for your claude.ai account at claude.ai/customize/plugins, and the cloud threads that Claude starts load them", [projects docs](https://code.claude.com/docs/en/claude-projects#get-skills-plugins-connectors-and-tools-into-threads)). A repository's `.claude/settings.json` `env` is "Not applied" there: set `CACHE_CLIFF_*` variables in the cloud environment, or commit `.claude/cache-cliff.json` to the repository | not checked |
| A project thread run on your computer (Remote Control) | Uses your machine's setup, like the terminal | checked |
| claude.ai chat | Plugin hooks and agents are "Ignored, except in a conversation with the unified Claude experience" ([component support](https://claude.com/docs/plugins/platform-support#compare-component-support-by-app)) | — |

## How it works

On every prompt (`UserPromptSubmit`) the hook reads your session transcript and measures:

| Symbol | Meaning | Where it comes from |
|---|---|---|
| `C` | context re-read on each step | last model call: input + cache read + cache write |
| `S` | context of a fresh session | first model call of this session (or your setting) |
| `H` | handoff note you carry over | setting, default 4k |
| `miss` | share of the context re-written per warm step | mean cache writes per warm step ÷ `C`, latest 20 warm steps of this session |
| `ttl` | cache lifetime | 60 min if 1-hour cache writes are seen, else 5 min; without a transcript (Claude Projects) 60 min, Claude Code's default for the main conversation on a subscription ([prompt caching](https://code.claude.com/docs/en/prompt-caching#which-ttl-each-request-gets)) |
| `N` | steps you still expect | setting, default 10 |

Prices are Anthropic list prices per model: `r` = cache hit ÷ input, `w` = cache write ÷ input.

```text
D     = miss · C                 tokens written per step, the same on both sides; the context grows by D per step
stay  = Σ over N steps of ((C + k·D)·r + D·w)
fresh = handoff turn here (C·r + H output) + Σ over N steps of ((S + H + k·D)·r + D·w), first step written at w
hint when fresh < stay · (1 − min_saving_pct / 100)   (min_saving_pct = 20 by default)
```

Both sides count the N steps after this turn. The exact formulas, with the cold-cache cases, are in [how it works](docs/how-it-works.md#break-even).

Break-even context with `N = 10`, `H = 4,000` and a measured miss of 2.1% on Opus 5.5 (computed by `costs()`; the 1-hour column uses 1h cache writes). The first number is where a fresh session becomes cheaper at all. The second is where the hint fires with the default `min_saving_pct` of 20:

| Fresh session size | Warm cache, 1h TTL | Warm cache, 5 min TTL | After the cache expired |
|---|---|---|---|
| 30,000 tokens | 105,367 / 131,708 | 87,116 / 108,895 | 34,001 / 42,501 |
| 80,000 tokens | 260,317 / 325,397 | 215,228 / 269,035 | 84,001 / 105,001 |

## Formulas and their settings

Almost every number and text is a setting, and every default has one of three sources: **Anthropic docs** (linked), **measured** from your own session's transcript, or **your choice** (what you consider worth acting on).

| What | Formula | Settings | Source |
|---|---|---|---|
| Prices per model | input, 5m write, 1h write, cache hit; Haiku 5.5 has a higher tier above 100,000 prompt tokens, each request priced on its own prompt | `prices`, `default_model` | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Regional multiplier | both sums × multiplier (1.1 for US-only inference) | `price_multiplier` (1.0) | [Anthropic pricing](https://platform.claude.com/docs/en/about-claude/pricing) |
| Cache write price | 5m write = 1.25× input, 1h write = 2× input; default TTL 5 min | `cache_ttl_minutes` (0 = 60 if 1h writes are in the transcript, else 5) | [Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Cost per warm step | `(C + k·D)·r + D·w`, `D = miss·C` | `miss_rate` (0 = measured: mean cache writes per warm step ÷ `C` in this session) | measured; **no hint until `miss_rate_min_calls` calls** (your choice, 10) |
| First step after idle | written at `w` if idle > TTL, on both sides | — | [Prompt caching](https://platform.claude.com/docs/en/build-with-claude/prompt-caching) |
| Stay | `Σ ((C + k·D)·r + D·w)` over N steps, priced at the tier for `C` | `steps_ahead` (N) | `C` measured; N your choice |
| Move | handoff turn here + `Σ ((S + H + k·D)·r + D·w)` over N steps, first step written, priced at the tier for `S + H` | `fresh_start_tokens` (0 = first call of this session), `handoff_tokens` | `S` measured; H your choice |
| Image | `⌈w / 28⌉ × ⌈h / 28⌉` visual tokens after Anthropic's resize to the edge and token limits | `image_patch_px` (28), `image_max_edge` (2576), `image_max_visual_tokens` (4784; standard tier: 1568 / 1568) | [Vision](https://platform.claude.com/docs/en/build-with-claude/vision), [reference resize](https://platform.claude.com/docs/en/build-with-claude/vision-coordinates#resize-your-image-before-uploading) |
| Other attachments (PDF, unreadable image header) | not guessed: counted apart and named in the hint | — | — |
| Attachment detection | file signature (PNG, JPEG, GIF, WebP, PDF) at the start of a base64 string | — | file formats |
| Context without a transcript | `C = calibration · (S + chars / chars_per_token + image tokens)`, on by default, marked ESTIMATE | `estimate_without_transcript`, `chars_per_token`, `estimate_start_tokens`, `estimate_calibration`, `estimate_miss_rate`, `fresh_start_tokens` | measured on local sessions ([evidence](docs/evidence.md#estimate-without-a-transcript)); Anthropic publishes no fixed characters-per-token ratio |
| Hint again | after `remind_every_tokens` growth; restart if `C < reset_ratio · last hint` | `remind_every_tokens`, `reset_ratio`, `min_context_tokens` | your choice |
| Output-diet nudge | one tool result has more than `big_tool_output_chars` text characters, then every `diet_remind_chars`; images never nudge | `big_tool_output_chars`, `diet_remind_chars` | your choice |

Checked against Anthropic's own numbers in `tests/test_cache_cliff.py`: the docs' image table (200×200 → 64, 1920×1080 → 2,691, 3840×2160 → 2,576×1,449 and 4,784 tokens) and the A4 resize example at the standard tier (1075×1520 → 924×1307; the default high-resolution tier does not resize it). One note: the docs' standard-tier table shows 1269×952 for a 2000×1500 image, while their reference code returns 1270×952; the token cost is 1,564 either way, and the plugin follows the code.

Measured on 2026-12-14 with Claude Code and Haiku 5.5, one Read per run, no MCP servers and no hooks (`--strict-mcp-config`, `disableAllHooks`): a 1024×1024 PNG added exactly 1,368 tokens more context than a 28×28 PNG, which is the rule's 37 × 37 − 1 × 1. The tool-result wrapper around an image costs 81 tokens. Separately, a 2940×1714 screenshot reached the model as 2520×1469, exactly what the reference resize gives. Measurements taken with MCP servers or hooks on are noisy: Claude Code inserts server and hook messages between calls.

## Evidence

- [docs/how-it-works.md](docs/how-it-works.md): every formula, with its source.
- [docs/formats.md](docs/formats.md): the exact format of every output and file, its setting, golden test and check.
- [docs/evidence.md](docs/evidence.md): measurements and live checks, with date, model, command and cost.
- [docs/subagents.md](docs/subagents.md): what subagents inherit on each surface, and the built-in agents, with doc quotes; clean-worker [web access](docs/subagents.md#8-clean-worker-web-access) and why it is kept.

## Settings

Change the plugin options in `/plugin` (open **Installed**, select cache-cliff, choose **Configure options**), or put a JSON file at `~/.claude/cache-cliff.json` or `<project>/.claude/cache-cliff.json` ([example](examples/cache-cliff.json)). `CACHE_CLIFF_<KEY>` environment variables override everything.

| Key | Default | What it does |
|---|---|---|
| `steps_ahead` | `10` | `N`: steps you expect to keep working |
| `handoff_tokens` | `4000` | `H` |
| `handoff_prompt` | see [how it works](docs/how-it-works.md#handoff-and-advice) | instruction for `/cache-cliff:handoff`; `{handoff_tokens}` and `{work_dir}` are filled in |
| `advice_cli`, `advice_project` | see the code | last sentence of the hint in Claude Code and in Projects (`advice_project` with `project_handoff: advise`) |
| `project_handoff` | `self` | Claude Projects: `self` = when the hint fires and the task is long, Claude moves the work to a new thread by itself: handoff, asks the project's coordinator for a new thread with it, one line to you, closes the old thread (`advice_project_self`); `advise` = it only advises and you decide |
| `advice_project_self` | see the code | the instruction for `project_handoff: self` |
| `fresh_start_tokens` | `0` | `S`; `0` = the first model call of this session. Required for the no-transcript estimate |
| `miss_rate` | `0` | `0` = measured from this session |
| `miss_rate_min_calls` | `10` | no hint until the session has this many model calls to measure the miss rate |
| `cache_ttl_minutes` | `0` | `0` = 60 if 1h cache writes are in the transcript, else 5 (Anthropic's default); without a transcript (Claude Projects) 60, because Claude Code requests the 1-hour TTL for the main conversation on a Claude subscription within plan usage. Set `5` there if you pay with an API key or usage credits |
| `remind_every_tokens` | `50000` | hint again only after this much growth |
| `min_context_tokens` | `30000` | stay quiet below this |
| `min_saving_pct` | `20` | hint only when a fresh session is at least this % cheaper over the next `steps_ahead` steps; `0` = any saving |
| `reset_ratio` | `0.5` | context below this share of the last hint means it was compacted: hint anew |
| `show_to` | `auto` | `user`, `model`, `both`; `auto` = `both` in Claude Code, `model` in Projects |
| `surface` | `auto` | `cli` (`/clear`, `/compact`) or `project` (new thread only) |
| `estimate_without_transcript` | `true` | where there is no transcript (Projects): estimate `C`, marked ESTIMATE. Measured on held-out Claude Code sessions: context error median 7.5%, p90 21%; same hint decision 87.3%; the one Projects thread checked was at least 23% low ([evidence](docs/evidence.md#estimate-without-a-transcript)) |
| `estimate_start_tokens`, `estimate_calibration`, `estimate_miss_rate` | `78071`, `1.168`, `0.0142` | measured inputs of that estimate; replace with your own |
| `chars_per_token` | `2.2` | measured on tool output ([evidence](docs/evidence.md#languages)); Hebrew is about 1.38 |
| `trim_big_output` | `true` | Bash only: save a result above `trim_min_chars` to a file, Claude sees its start, end, error-like lines from the middle and the path |
| `trim_min_chars` | `4000` | trim a Bash result above this many characters (stdout + stderr); `0` = `big_tool_output_chars` |
| `trim_skip_commands` | `["cat", "head", "tail", "sed", "nl", "less", "more", "bat"]` | a command whose last part (after `&&`, `;`, before `\|`) starts with one of these reads a file on purpose and is never trimmed |
| `trim_signal_lines` | `40` | up to this many lines from the omitted middle that match `trim_signal_pattern` stay visible, with line numbers; `0` = none |
| `trim_signal_pattern` | errors, failures, tracebacks, warnings… | case-insensitive regex for those lines |
| `trim_signal_header` | see [formats](docs/formats.md#trim-marker) | the line above them |
| `trim_collapse_min` | `3` | a run of at least this many lines that differ only in digits shows as one line with `(xN similar lines, last: …)`; `0` = off |
| `output_dir` | `""` | folder for saved output; empty = `<state_dir>/out` (by default `~/.claude/cache-cliff/out`) |
| `work_dir` | `.claude/cache-cliff/work` | where `cache-cliff:clean-worker` saves results; relative = under the project; empty = don't mention the agent |
| `compact_window` | `0` | where Claude Code compacts; `0` = read from your Claude Code settings and env, default `auto` = 400,000 on 1M models |
| `context_windows` | `{}` | add or override window sizes, `{"model-id": tokens}`; built in: 1,000,000 for Fable 5.2, Fable 5.1, Opus 5.5, Sonnet 5.5, Haiku 5.5 |
| `stats_line` | `true` | after each reply: context vs window, cache expiry time, this turn's and the session's cost, next-steps sums |
| `stats_style` | `auto` | `full`, or `short` for chat (`Est. 92K/384K (24%) · cache till 13:35 · 10 steps $0.01 · new $0.02`); `auto`: short in Claude Projects |
| `stats_in_reply` | `auto` | `on`: at each prompt Claude also gets the stats line (as of the prompt) and ends its reply with it; since it is read after the reply, with a 1-hour TTL it shows the earliest expiry (`cache ≥ 16:02`), and with a 5-minute TTL it shows `cache 5 min, then cold` and prices the next steps as if the cache expired, for surfaces that do not show hook messages; `off`: never; `auto`: on in Claude Projects threads, where the Stop hook line is not shown (measured 2026-12-14) |
| `stats_in_reply_text` | see [formats](docs/formats.md#stats-line) | the instruction that carries the line; `{line}` is filled in |
| `stats_in_reply_update_text` | see [formats](docs/formats.md#stats-line) | the line given again during the reply after an agent call or a cut Bash output, with the new counts |
| `output_prices` | `{}` | add or override output prices, `{"model-id": usd}` or tiers |
| `output_diet` | `true` | session-start rule and big-output nudge |
| `long_output_chars` | `3000` | what counts as "long" in the rule; half of it is also how much of a cut Bash output Claude sees at each end (`trim_keep_chars: 0`) |
| `big_tool_output_chars` | `10000` | nudge after one tool result above this |
| `diet_remind_chars` | `100000` | nudge again only after this much more tool output |
| `search_tool` | `the Grep tool (ripgrep) or rg` | what the rule recommends |
| `echo_tools` | `["Write", "Edit", "MultiEdit", "NotebookEdit"]` | tools whose hook output echoes the file while Claude sees only a short confirmation: their output is not counted or nudged |
| `diet_ignore_tools` | `[]` | tools never nudged, e.g. `["Read"]`; env: comma-separated |
| `diet_rule` | see [formats](docs/formats.md#output-diet-rule) | the session-start rule; `{long}` and `{search}` are filled in |
| `worker_note` | see [formats](docs/formats.md#output-diet-rule) | added to the rule to mention `cache-cliff:clean-worker`; `{work}` is filled in; empty = not mentioned |
| `worker_model_rule` | see [subagents](docs/subagents.md#5-clean-worker-model) | added after `worker_note`: how Claude picks the clean-worker model by difficulty; `{min}`, `{max}`, `{default}` are filled in; empty = no rule (the range still applies) |
| `worker_model_default` | `sonnet` | clean-worker model when the caller names none (`haiku`, `sonnet`, `opus`, `fable`); `caller` (or empty in a file) = the caller's model |
| `worker_model_min`, `worker_model_max` | `haiku`, `opus` | the cheapest and the most expensive model clean-worker may run on; a call outside the range (or with no model while a default is set) is denied once with the model to use, so Claude calls again with it |
| `worker_effort` | `medium` | effort of clean-worker. The agent file sets `medium`, the Claude Code default of Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5 ([model config](https://code.claude.com/docs/en/model-config)), so it does not inherit a higher session effort; another value is passed through the Agent tool's `effort` parameter, and a call with a different effort is sent back once per `validate_retries` like the model. `CLAUDE_CODE_EFFORT_LEVEL` still wins |
| `worker_effort_rule`, `worker_effort_text` | see `scripts/cache_cliff.py` | the line added to the session-start rule when `worker_effort` is not `medium`, and the message for a call with another effort |
| `worker_bash` | `false` | let `cache-cliff:clean-worker` run Bash. Off: every Bash call inside it is denied (`worker_bash_text`). On: commands that send data out are still denied (`worker_net_text`): curl/wget uploads and non-GET methods, `gh` writes, `git push`, ssh/scp/nc, rsync to a remote host |
| `worker_bash_text`, `worker_net_text` | see [subagents](docs/subagents.md#6-clean-worker-bash) | the reasons Claude is given when clean-worker Bash is denied; `{why}` names the command part |
| `worker_rules_file` | `""` | a text file whose rules are added to every clean-worker task at SubagentStart; relative = under the project; empty = none. Example: [examples/worker-rules.md](examples/worker-rules.md) |
| `worker_rules_max_chars` | `4000` | a longer rules file is cut here, with a note |
| `worker_rules_text`, `worker_rules_cut_text`, `worker_rules_missing_text` | see [subagents](docs/subagents.md#7-clean-worker-rules) | how the rules are added; the note when they are cut; the note when the file cannot be read |
| `worker_model_text` | see [subagents](docs/subagents.md#5-clean-worker-model) | what Claude is told when its clean-worker model is outside the range; `{used}`, `{asked}`, `{min}`, `{max}`, `{default}` are filled in |
| `default_model` | `claude-opus-5-5` | price table for unknown models |
| `prices` | `{}` | add or override models: `{"id": [input, w5m, w1h, hit]}` or tiers `{"id": [[100000, [..]], [null, [..]]]}` |
| `price_multiplier` | `1.0` | e.g. `1.1` for US-only inference |
| `image_patch_px` | `28` | Anthropic's visual-token patch |
| `image_max_edge` | `2576` | high-resolution tier; `1568` for standard-tier models |
| `image_max_visual_tokens` | `4784` | high-resolution tier; `1568` for standard-tier models |
| `log_file` | `""` | one line per prompt with every input of the formula ([format](docs/formats.md#log-file-line)) |
| `state_dir` | `""` | per-session state and saved output; empty = `~/.claude/cache-cliff` |
| `auto_compact_tokens` | `400000` | where `auto` compacts on current 1M models (Claude Code 2.1.334 changelog) |
| `disabled_1m_window` | `200000` | the window with `CLAUDE_CODE_DISABLE_1M_CONTEXT=1` |
| `estimate_error` | `median 7.5%, p90 21%` | measured error shown in an ESTIMATE hint; update it when you recalibrate |
| `trim_keep_chars` | `0` | characters kept at the start and at the end of each trimmed stream; `0` = `long_output_chars / 2` |
| `handoff_template` | `""` | your own handoff template; empty = [templates/handoff.md](templates/handoff.md). Its frontmatter keys and `#` headers are what the check requires |
| `handoff_file` | `handoff-{date}-{time}-{session8}.md` | name of a new handoff file in `work_dir`; never overwritten: `-2`, `-3` are added |
| `handoff_latest` | `handoff-latest.md` | copy of the last valid handoff, for `/clear` and paste; empty = no copy |
| `handoff_required` | `["Goal", "Next step"]` | handoff sections that may not be `none` |
| `handoff_numbered` | `["Left"]` | sections that must be a numbered list |
| `handoff_code` | `["Commands"]` | sections that must hold ``` code blocks |
| `handoff_one_line` | `["Next step"]` | sections of exactly one line |
| `worker_template` | `""` | your own clean-worker result template; empty = [templates/worker-result.md](templates/worker-result.md) |
| `worker_file` | `result-{date}-{time}-{agent8}.md` | name of a new clean-worker result file in `work_dir`; never overwritten |
| `worker_required` | `["Task", "Result"]` | result sections that may not be `none` |
| `worker_reply_max_lines`, `worker_reply_max_chars` | `5`, `600` | clean-worker reply: `File: <path>`, then at most this summary |
| `validate_retries` | `3` | how many times Claude is sent back to fix a file or a reply; then you are told |
| `stats_parts` | `["context", "compacted", "cache", "turn", "session", "subagents", "next", "agents", "files"]` | which parts the stats line shows, in this order |
| `compacted_label_turns` | `3` | after a compaction, your next this-many messages show `compacted` in the stats line; `0` = never |
| `stats_separator` | ` · ` | between parts of the stats and status lines |
| `stats_texts` | see [formats](docs/formats.md#stats-line) | every piece of the stats and status lines; set only the keys you change |
| `time_format` | `%H:%M` | cache expiry time in the stats line (`strftime`) |
| `time_zone` | `""` | IANA time zone for that time, e.g. `Asia/Jerusalem`; empty = the system's local time, marked ` UTC` when that is UTC (cloud containers). In a Claude Code cloud environment set the environment variable `CACHE_CLIFF_TIME_ZONE` |
| `money_small_below` | `0.01` | sums below this show 4 decimals |
| `ledger` | `true` | record each trim and each cache-cliff text the model reads in `<state_dir>/ledger.sqlite`; `/cache-cliff:gain` sums it up |
| `local_currency` | `""` | `/cache-cliff:gain` also shows the net sum in this currency, e.g. `₪`; empty = dollars only |
| `local_per_usd` | `0` | units of `local_currency` per dollar, e.g. `3.32`; `0` = dollars only |

Texts. Each is a template; `{name}` fields are filled in, and a text with an unknown field falls back to the default. Defaults and fields: [docs/formats.md](docs/formats.md).

| Key | What it is |
|---|---|
| `gain_texts` | the `/cache-cliff:gain` report; set only the keys you change |
| `hint_text` | the break-even hint; built from `hint_cold_text`, `hint_warm_text`, `hint_after_text`, `hint_handoff_turn_text`, `hint_share_text`, `hint_measured_text` or `hint_estimate_text`, `hint_unsized_text`, and the advice |
| `hint_cold_text`, `hint_warm_text`, `hint_share_text`, `hint_measured_text`, `hint_estimate_text`, `hint_unsized_text` | pieces of the hint |
| `hint_payoff_text` | `A fresh session pays off after {n} {steps}; if fewer steps are left, staying here is cheaper. ` — the break-even step count, put before the advice ([formula](docs/how-it-works.md#break-even-steps)) |
| `hint_payoff_now_text` | `A fresh session is cheaper from the next step. ` — used instead of `hint_payoff_text` when the break-even is 1 step |
| `hint_after_text` | ` after this one` — this turn runs in this session either way, so both sides count the steps after it |
| `hint_handoff_turn_text` | `, writing the handoff here included` — the fresh side also pays one turn here to write the handoff (the context re-read warm plus `handoff_tokens` of output) |
| `cache_warm_text`, `cache_expired_text` | cache state in the hint and the status line |
| `nudge_text` | the output-diet nudge after a big tool result |
| `trim_marker` | the line put where Bash output was cut |
| `handoff_latest_text` | the part of the handoff instruction about the latest copy |
| `worker_start_text` | what the clean-worker is told when it starts |
| `invalid_file_text`, `invalid_reply_text`, `invalid_handoff_reply_text`, `gave_up_text` | what Claude is told when a handoff, a result file, a clean-worker reply or a handoff reply does not match its format, and what you are told after `validate_retries` |
| `format_error_text` | shown instead of any output that is malformed (for example your own text with a broken field) |
| `config_error_text` | shown at session start when a setting is not valid |

## FAQ

**Does it cost tokens?** A little. Claude gets the session-start rule once per session (`claude plugin details cache-cliff` shows the always-on count), the hint when it fires, an occasional one-line nudge, and in Projects the stats line it adds to its reply. The math itself is plain Python.

**I'm on a subscription, not the API.** cache-cliff uses list prices as a relative measure. Anthropic does not publish how plan usage maps to tokens.

**Why not just `/compact`?** Compaction is often the right move, and the hint offers it. A handoff plus `/clear` gives you a smaller, cleaner start when the task changes direction.

**Can Claude Code compact an idle session by itself?** Yes: "If you leave a long conversation idle while it is on the one-hour TTL, Claude Code can compact it" (v2.1.290+, setting `idleCompaction`, [prompt caching](https://code.claude.com/docs/en/prompt-caching#compacting-the-conversation)). Then the next prompt does not re-read the whole old context, and the cache-expired hint may not fire.

**Do Russian, Hebrew and English cost differently?** Yes: the same text takes a different number of tokens. All money and token figures come from the token counts Anthropic reports for each call, so they are exact in any language. The output-diet thresholds (`long_output_chars`, `big_tool_output_chars`, `diet_remind_chars`) are in characters, like Claude Code's own output limits; lower them if you mostly work in a language that takes more tokens per character.

**Is my data sent anywhere?** No. See [SECURITY.md](SECURITY.md).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE) © 2026 Igor Markin. See [NOTICE](NOTICE). The name and logo are not licensed for forks.

Not affiliated with or endorsed by Anthropic.
