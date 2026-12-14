<p align="center">
  <img src="assets/banner.svg" alt="cache-cliff: know when your Claude Code session costs more than starting fresh" width="100%">
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <a href="https://github.com/igor-markin/cache-cliff/actions/workflows/test.yml"><img alt="tests" src="https://github.com/igor-markin/cache-cliff/actions/workflows/test.yml/badge.svg"></a>
  <img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-3776AB.svg">
  <img alt="Zero dependencies" src="https://img.shields.io/badge/dependencies-0-success.svg">
  <img alt="Claude Code plugin" src="https://img.shields.io/badge/Claude%20Code-plugin-D97757.svg">
</p>

<p align="center"><b>Your long Claude Code session is quietly re-reading 300k tokens on every step.<br>
cache-cliff tells you the moment a fresh session becomes cheaper — in dollars, from your own transcript.</b></p>

---

## Why

Prompt caching makes long sessions feel free. They are not:

- **Every step re-reads the whole context.** A cache hit costs 5% of the input price on Opus and Sonnet. That is small per token and large per 300k tokens.
- **The cache is never hit 100%.** Across ~25 billion cached tokens in one real project, about **2.1%** of the context was re-written on each step, at **2×** the input price.
- **The cache expires.** After the TTL (5 minutes or 1 hour), your next prompt re-writes *everything* at 1.25–2×.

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

That's it. No dependencies, no API keys, no network.

## What you see

When staying is more expensive than moving, you get one line, once:

```text
🧗 cache-cliff: This session re-reads ~312k tokens per step. The next ~10 steps cost ~$1.14 here
vs ~$0.38 in a fresh session (list prices, claude-opus-5-5). If the task is long: finish the current
action, write a short handoff (done / left / key files), then /clear and paste it — or /compact.
```

After an idle break it also tells you the cache has gone cold, because that turn re-writes the whole context anyway.

## Where it works

| Surface | How `C` is known | What the hint suggests |
|---|---|---|
| Claude Code (terminal, IDE) | measured from the session transcript | handoff, then `/clear` — or `/compact` |
| Claude Desktop (Code) | measured from the session transcript | handoff, then `/clear` — or `/compact` |
| Claude Projects threads and other hosted sessions without a transcript | estimated: the plugin counts characters of tool output, your prompts and Claude's replies (`chars_per_token`, default 3) | handoff, then continue in a **new thread** — there is no `/compact` there |

The surface is detected automatically (`surface: auto`); after an automatic compaction the count restarts. In Projects the hint goes to Claude by default (`show_to: auto`), and Claude passes it on to you in its reply. Hooks run only where Claude Code runs; plain claude.ai chats without Claude Code do not run plugins.

## Output diet

Most of a long session is tool output that is re-read on every step. With `output_diet` on (default), cache-cliff:

- adds one rule at session start: answers or output longer than `long_output_chars` (default 3,000) go to a file, and the chat gets a short summary and the path; long command output is read with `search_tool` (default: the Grep tool, which runs on ripgrep, or `rg`);
- after a single tool result longer than `big_tool_output_chars` (default 10,000) gives Claude a one-line nudge, at most once per `diet_remind_chars` (100,000) of tool output.

Note: Claude's own words cost about the same in a file as in the chat; the saving comes from shorter replies and from big tool output that never enters the context. Hooks cannot shorten the output of built-in tools.

## How it works

On every prompt (`UserPromptSubmit`) the hook reads your session transcript and measures:

| Symbol | Meaning | Where it comes from |
|---|---|---|
| `C` | context re-read on each step | last model call: input + cache read + cache write |
| `S` | context of a fresh session | first model call of this session (or your setting) |
| `H` | handoff note you carry over | setting, default 4k |
| `miss` | share re-written per warm step | this session's cache writes ÷ (reads + writes) |
| `ttl` | cache lifetime | 60 min if 1-hour cache writes are seen, else 5 min |
| `N` | steps you still expect | setting, default 10 |

Prices are Anthropic list prices per model: `r` = cache hit ÷ input, `w` = cache write ÷ input.

```text
step  = (1 − miss) · r + miss · w
first = w if idle > ttl, else step
stay  = C · (first + (N − 1) · step)
fresh = (S + H) · (w + (N − 1) · step)
hint when stay > fresh
```

Typical break-even with `N = 10` on Opus 5.5:

| Fresh session size | Warm cache | After an idle break |
|---|---|---|
| 30k tokens (plain CLI) | ~106k | ~35k |
| 80k tokens (heavy setup) | ~261k | ~85k |

## Settings

Change them in `/config` (plugin options), or put a JSON file at `~/.claude/cache-cliff.json` or `<project>/.claude/cache-cliff.json` ([example](examples/cache-cliff.json)). `CACHE_CLIFF_<KEY>` environment variables override everything.

| Key | Default | What it does |
|---|---|---|
| `steps_ahead` | `10` | `N`: steps you expect to keep working |
| `fresh_start_tokens` | `0` | `S`; `0` measures it from this session |
| `handoff_tokens` | `4000` | `H` |
| `miss_rate` | `0` | `0` measures it from this session (fallback `0.021`) |
| `cache_ttl_minutes` | `0` | `0` detects 5 vs 60 from usage |
| `remind_every_tokens` | `50000` | hint again only after this much growth |
| `min_context_tokens` | `30000` | stay quiet below this |
| `show_to` | `auto` | `user`, `model`, `both`; `auto` = `both` in Claude Code, `model` in Projects |
| `surface` | `auto` | `cli` (`/clear`, `/compact`) or `project` (new thread only) |
| `chars_per_token` | `3.0` | estimate only: lower it (≈2) for Cyrillic- or JSON-heavy sessions |
| `output_diet` | `true` | session-start rule and big-output nudge |
| `long_output_chars` | `3000` | what counts as "long" in the rule |
| `big_tool_output_chars` | `10000` | nudge after one tool result above this |
| `diet_remind_chars` | `100000` | nudge again only after this much more tool output |
| `search_tool` | `the Grep tool (ripgrep) or rg` | what the rule recommends |
| `diet_ignore_tools` | `[]` | tools never nudged, e.g. `["Read"]`; env: comma-separated |
| `binary_chars` | `5000` | what an image or other attachment counts as, instead of its base64 length |
| `diet_rule` | — | your own rule text; `{long}` and `{search}` are filled in |
| `default_model` | `claude-opus-5-5` | price table for unknown models |
| `log_file` | — | one line per prompt, to calibrate your own numbers |
| `prices` | — | add or override models: `{"id": [input, w5m, w1h, hit]}` |

## FAQ

**Does it cost tokens?** Only the one-line hint when it fires. The math is plain Python.

**I'm on a subscription, not the API.** List prices are still the best public proxy for how fast you burn your usage limits. Treat the dollars as a relative measure.

**Why not just `/compact`?** Compaction is often the right move, and the hint offers it. A handoff plus `/clear` gives you a smaller, cleaner start when the task changes direction.

**Is my data sent anywhere?** No. See [SECURITY.md](SECURITY.md).

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[Apache License 2.0](LICENSE) © 2026 Igor Markin. See [NOTICE](NOTICE). The name and logo are not licensed for forks.

Not affiliated with or endorsed by Anthropic.
