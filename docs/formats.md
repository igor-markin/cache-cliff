# Formats

Every output and file of cache-cliff has one fixed format. Each format below lists:
- **Formatter**: the only function in `scripts/cache_cliff.py` that builds it.
- **Settings**: the settings that hold its text; defaults are below.
- **Golden test**: the test that asserts the exact default output.
- **Runtime check**: what the code checks before emitting it.

Common rules:
- **Numbers:** thousands separator `,` (`286,884`).
- **Money:** US dollars at Anthropic list prices, `$1,234.56`. Sums below `money_small_below` (0.01) show 4 decimals (`$0.0042`).
- **Percentages:** whole (`72%`) in the stats and status lines, one decimal (`88.8%`) in the hint.
- **Times:** local `HH:MM` in the stats line (`time_format`, in `time_zone` when set). ISO 8601 with the time zone in files (`2026-12-14T12:05:00+02:00`). UTC with `Z` in the log.
- **Text templates:** `{name}` fields are filled in. A template with an unknown field falls back to the default text.

The runtime check is `checked()`. An output is emitted only if:
- it is a non-empty string;
- it has no unfilled `{field}`;
- where the format is one line, it is one line.

Otherwise you see `format_error_text` instead, naming the setting to fix:

```text
cache-cliff: the stats line was not shown because it is malformed: it has the unfilled field {x}. Check the setting stats_texts.
```

`tests/test_formats.py` also has audit tests:
- `Audit.test_no_text_built_outside_formatters` fails if any function other than the formatters, validators and file-name builders builds text with an f-string.
- `Audit.test_emitted_strings_come_from_settings` fails if `main()` prints a literal string.

| Artifact | Formatter | Settings | Golden test | Runtime check | Validator |
|---|---|---|---|---|---|
| [Hint](#hint) | `fmt_hint` | `hint_*`, `cache_*_text`, `advice_*`, `estimate_error` | `Golden.test_hint_*` | `checked` | — |
| [Nudge](#nudge) | `fmt_nudge` | `nudge_text` | `Golden.test_nudge` | `checked`, one line | — |
| [Output-diet rule](#output-diet-rule) | `diet_rule` | `diet_rule`, `worker_note` | `Golden.test_diet_rule_and_block_text` | `checked` | — |
| [Stats line](#stats-line) | `fmt_stats` | `stats_parts`, `stats_separator`, `stats_texts`, `time_format`, `time_zone`, `money_small_below`, `stats_in_reply_text` | `Golden.test_stats_line_*` | `checked`, one line | — |
| [Status line](#status-line) | `fmt_status` | `stats_texts` (`status_*`), `stats_separator` | `Golden.test_status_line` | `checked`, one line | — |
| [Trim marker](#trim-marker) | `fmt_trim_marker` | `trim_marker`, `trim_keep_chars` | `Golden.test_trim_marker`, `Texts.test_trim_keep_and_marker` | `checked`, one line | — |
| [Handoff file](#handoff-file) | template + Claude | `handoff_*` | `StrictFiles.*` | — | `validate_doc` after every Write/Edit |
| [clean-worker result file](#clean-worker-result-file) | template + the agent | `worker_*` | `StrictFiles.test_worker_start_reply_and_file` | — | `validate_doc` after every Write/Edit |
| [clean-worker reply](#clean-worker-reply) | the agent | `worker_reply_max_*` | `StrictFiles.test_worker_start_reply_and_file` | — | `check_reply` at PreToolUse of `SubagentHandback`, else at SubagentStop |
| [Settings report](#settings-report) | `fmt_settings_report` | — | `Golden.test_settings_report_header_and_rows`, `HookOutput.test_command_modes_print_valid_text` | `checked` (templates may be shown) | — |
| [Handoff instruction](#handoff-file) | `handoff_prompt` | `handoff_prompt`, `handoff_latest_text` | `Handoff.*`, `HookOutput.test_command_modes_print_valid_text` | `checked` | — |
| [Gain report](#gain-report) | `fmt_gain` | `gain_texts`, `local_currency`, `local_per_usd`, `money_small_below` | `Ledger.*` | `checked` | — |
| [Hook JSON output](#hook-json-output) | `emit` | — (fixed by Claude Code) | `HookOutput.*` | `hook_output_problems` | — |
| [Settings file](#settings-file-cache-cliffjson) | you | — | `ConfigSchema.*` | — | `config_problems` on every load |
| [Log file line](#log-file-line) | `fmt_log`, `fmt_log_line` | — (fixed, machine-readable) | `Golden.test_log_line` | — | — |
| [State file](#state-file) | `save_state` | — (internal) | `Golden.test_state_file_is_json_object` | — | — |

## Hint

Shown at `UserPromptSubmit`: to you as `systemMessage`, to Claude as `additionalContext` (setting `show_to`).

```text
🧗 cache-cliff: {cold}Each step re-reads {tokens} tokens ({how}{share}).{warm} Your next {steps} steps (setting steps_ahead) cost {stay} here vs {fresh} in a fresh session of {start} + {handoff} handoff tokens (Anthropic list prices, {model}). {advice}
```

| Field | Source |
|---|---|
| `cold` | `hint_cold_text` when idle > TTL: `The cache expired ({idle} min idle, TTL {ttl} min), so this turn re-writes it. ` |
| `how` | `hint_measured_text`: `measured from this session, cache miss {miss}`. Or `hint_estimate_text`, followed by `hint_unsized_text` |
| `share` | `hint_share_text`: `, {pct} of {compact} tokens; Claude Code compacts at or before that point ({source})`. On `auto` at 400K Claude Code compacts at about 367K |
| `warm` | `hint_warm_text`: ` Cache {cache}.`, where `{cache}` is `cache_warm_text` (`warm, {left} of {ttl} min left`) |
| `advice` | the break-even step count, then `advice_cli`; in Projects `advice_project_self` (`project_handoff: self`) or `advice_project`. The step count is `hint_payoff_now_text` (`A fresh session is cheaper from the next step. `) when it is 1, else `hint_payoff_text` (`A fresh session pays off after {n} {steps}; if fewer steps are left, staying here is cheaper. `), and nothing past 100 steps |

Example:

```text
🧗 cache-cliff: Each step re-reads 355,000 tokens (measured from this session, cache miss 0.5%, 88.8% of 400,000 tokens; Claude Code compacts at or before that point (auto)). Cache warm, 58 of 60 min left. Your next 10 steps (setting steps_ahead) cost $0.85 here vs $0.34 in a fresh session of 30,000 + 4,000 handoff tokens (Anthropic list prices, claude-opus-5-5). A fresh session pays off after 4 steps; if fewer steps are left, staying here is cheaper. If the task is long: finish the current action, write a short handoff (done / left / key files), then /clear and paste it — or /compact. The /cache-cliff:handoff command writes it for you. Short task left? Just finish here.
```

## Nudge

One line, added to Claude's context after a big tool result:

```text
cache-cliff: that Bash result was 32,000 characters and is now re-read on every step. Next time write long output to a file and read only what you need with the Grep tool (ripgrep) or rg; keep chat replies under 3000 characters with a file link for the rest.
```

Fields: `{tool}`, `{chars}`, `{search}`, `{long}`.

## Output-diet rule

Added to Claude's context at session start. It is `diet_rule` (fields `{long}`, `{search}`), followed by `worker_note` (field `{work}`) when `work_dir` is set. See the golden test for the full default text.

## Stats line

One line after each reply, shown only to you (`systemMessage` of the Stop hook). Without a transcript (claude.ai project threads) it is built from the hint's estimate, starts with the `estimate` piece (`ESTIMATE (no transcript) `) and has no `turn` or `session` part; off with `estimate_without_transcript: false`. Projects does not render it (measured 2026-12-14: the Stop hook ran and its line was not shown), so there `stats_in_reply` (`auto`) hands Claude the same line at each prompt inside `stats_in_reply_text` (`cache-cliff: add this line, verbatim, on a line of its own, once per turn: at the end of your last message to the person in this turn only, not in earlier ones; after it leave an empty line and then a line with --- (a horizontal rule). Put it in a plain text message (post_message in Projects), never in the text of a widget, card or question block: that text is only a preview and the person does not see it (setting stats_in_reply): {line}`. A widget's text is only its preview: on 2026-12-14 a thread ended its turns with a question block and the person never saw the line. The rule separates turns in the chat.), one line, and Claude ends its reply with it. That line is as of the prompt.

```text
{prefix}{context}{sep}{compacted}{sep}{cache}{sep}{turn}{sep}{session}{sep}{subagents}{sep}{next}{sep}{agents}{sep}{files}
```

- The parts and their order come from `stats_parts`; a part with no data is left out.
- `sep` is `stats_separator` (` · `).
- The compaction point (`{compact}`) honours `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`: it is that percentage of the auto-compact window less 20,000 tokens, with the source `80% override`. Measured in a Claude Projects thread on 2026-12-14 with `get_session`: window 500,000 and 80% gave `effective_window` 480,000 and `threshold` 384,000.
- Pieces are in `stats_texts`:

| Key | Default |
|---|---|
| `prefix` | `🧗 ` |
| `context` | `{tokens} tokens` |
| `estimate` | `ESTIMATE (no transcript) ` (only without a transcript) |
| `compacts` | ` · compacts at {compact}{source}, {pct} used` |
| `compacts_source` | ` ({source})`, left out when the source is the window |
| `compact_off` | ` · window {compact}, {pct} used (auto-compact off)` |
| `window` | ` · window {window}`, only when the window differs from the compaction point |
| `compacted`, `short_compacted` | `compacted`, `compacted` (add `{time}` for when): after a compaction, for your next `compacted_label_turns` (3) messages. The time comes from the `SessionStart` (`source: compact`) or `PostCompact` hook |
| `cache_warm`, `cache_expired` | `cache warm until {until}`, `cache expired` |
| `cache_from`, `short_cache_from` | `cache warm until {until} or later`, `cache ≥ {until}`: in the line added to the reply (`stats_in_reply`) with a 1-hour TTL. The line is made at the prompt and every call in the reply renews the cache, so prompt time + TTL is the earliest expiry |
| `cache_ttl`, `short_cache_ttl` | `cache lives {ttl} min, then re-written`, `cache {ttl} min, then cold`: the same with a 5-minute TTL, which usually runs out before the reply is read; the `next` sums then assume a cold first step |
| `turn`, `session`, `unpriced` | `this turn {usd}`, `session {usd}`, ` (+{n} without a list price)` |
| `subagents` | `subagents {n} ({kinds}) {usd}`, where kinds are `2 cache-cliff:clean-worker, 1 Explore` (most first) |
| `next` | `next {steps}: {stay} here / {fresh} fresh` |
| `agents`, `short_agents` | `agents this session: {models}{turn}`, `{models}{turn}`: the Agent calls of this session by model (`1 haiku, 2 sonnet`; a clean-worker call that named no model counts as `worker_model_default`; `agent` for other calls that named none), shown until the session ends; left out while there are none. Counted from the Agent tool's input at PostToolUse and kept in the session's state file, so it works without a transcript |
| `files`, `short_files` | `{n} tool outputs saved to a file this session{turn}`, `{n} {files}{turn}` (`1 file`, `3 files (+1)`): tool outputs of this session that went to a file: Bash outputs cut by `trim_big_output`, and outputs Claude Code saved to a file itself (`persistedOutputPath`); shown until the session ends, left out while there are none |
| `turn_count`, `short_turn_count` | ` (+{n} this turn)`, ` (+{n})`: the `{turn}` of `agents` and `files`, how many of them this turn added; empty when it added none |

Example:

```text
🧗 286,884 tokens · compacts at 400,000 (auto), 72% used · window 1,000,000 · cache warm until 13:10 · this turn $0.97 · session $43.18 · subagents 3 (2 cache-cliff:clean-worker, 1 Explore) $0.21 · next 10: $0.76 here / $1.37 fresh
```

The same line added to a reply in Claude Projects (short style; no transcript there, so the TTL is the subscription default, 1 hour):

```text
🧗 Est. 134K/384K (35%) · cache ≥ 16:02 · 10 steps $0.42 · new $0.89 · 1 haiku · 2 files
```

The line is made at the prompt, before the reply runs. When an agent finishes or an output is cut during the reply, cache-cliff gives Claude the line again with the new counts (`stats_in_reply_update_text`), and Claude uses the latest one.

With `cache_ttl_minutes: 5` (API key or usage credits) the next steps are priced with a cold first step:

```text
🧗 Est. 134K/384K (35%) · cache 5 min, then cold · 10 steps $0.99 · new $0.61
```

## Status line

`cache_cliff.py statusline`: one line.

```text
{prefix}{status_context}{status_compacts}{window}{sep}{status_cache}{status_next | status_measuring}
```

Examples:

```text
🧗 286,884 / 400,000 until compaction (72%) · window 1,000,000 · cache warm, 58 of 60 min left · next 10: $0.85 here, $0.34 fresh
🧗 286,884 / 400,000 until compaction (72%) · window 1,000,000 · cache warm, 58 of 60 min left · measuring (3/10 calls)
🧗 cache-cliff: waiting for the first model call
```

## Trim marker

For a Bash stream longer than `2 × keep`, where `keep` = `trim_keep_chars`, or `long_output_chars / 2` when that is 0, ANSI codes and carriage-return progress are dropped, runs of `trim_collapse_min` or more lines that differ only in digits become one line, and Claude sees:

```text
<first keep characters>
[cache-cliff: 47,000 of 50,000 characters omitted. Full output: /path/s-1.txt. Read only the lines you need with the Grep tool (ripgrep) or rg.]
[cache-cliff: lines from the omitted part that look like errors or warnings, by line number:]
812: FAILED tests/test_x.py::test_y - AssertionError
<last keep characters>
```

The second header (`trim_signal_header`) and the numbered lines appear only when the omitted middle has lines matching `trim_signal_pattern`; at most `trim_signal_lines`, first and last halves with `…` between. Line numbers are those of the saved file. A collapsed run reads `<first line>  (x120 similar lines, last: <last line>)`. If collapsing alone makes the stream short enough, Claude sees all of it plus the marker line.

The full output is saved as `<output_dir>/<session id>-<n>.txt`, with `--- stderr ---` between stdout and stderr.

## Handoff file

`/cache-cliff:handoff` creates a new file named by `handoff_file`:
- the default is `handoff-YYYY-MM-DD-HHMM-<first 8 characters of the session id>.md` in `work_dir`;
- an existing file is never reused: `-2`, `-3` and so on are added;
- the file comes from [templates/handoff.md](../templates/handoff.md), and the plugin fills in the frontmatter with measured values: `created` (ISO 8601 with time zone), `session`, `project_dir`, `model`, `context_tokens`.

Claude fills in the sections. After every Write or Edit of a file whose frontmatter has `cache_cliff_handoff:`, `validate_doc` checks the following:
1. The frontmatter keys are exactly the template's, in order, and none is empty.
2. The `#` headers are exactly the template's, in order: Goal, Done, Left, Key files, Commands, Decisions and constraints, Open questions, Next step. A `#` line inside a code block is not a header.
3. No `<fill in` placeholder is left, and no section is empty; `none` is allowed.
4. The `handoff_required` sections (Goal, Next step) are not `none`.
5. Each `handoff_numbered` section (Left) is a numbered list starting with `1.`.
6. Each `handoff_code` section (Commands) has ``` code blocks.
7. Each `handoff_one_line` section (Next step) is exactly one line.
8. The size is at most `handoff_tokens`, counted as characters ÷ `chars_per_token`.

If the file is not valid, Claude gets `invalid_file_text`, which lists every problem, and fixes the file. After `validate_retries` attempts, you get `gave_up_text`. Once the file is valid, the plugin copies it to `handoff_latest` (`handoff-latest.md`).

A full valid example: [handoff-example.md](handoff-example.md).

## Handoff reply

After `/cache-cliff:handoff`, Claude's reply must be at most two lines: line 1 is exactly the path of the new handoff file (backticks allowed), line 2 the Next step line. The Stop hook checks it with `check_handoff_reply`. If it is not valid, Claude is kept going with `invalid_handoff_reply_text` (Stop `decision: block`). After `validate_retries` attempts, you get `gave_up_text`.

## clean-worker result file

When `cache-cliff:clean-worker` starts (`SubagentStart`), the plugin creates a new file from [templates/worker-result.md](../templates/worker-result.md):
- it is named by `worker_file`, default `result-YYYY-MM-DD-HHMM-<agent id 8>.md`;
- an existing file is never reused: `-2`, `-3` and so on are added;
- the frontmatter is `cache_cliff_result`, `created`, `agent`, `session`, `project_dir`;
- the headers are Task, Result, Sources, Open questions;
- the agent is told the path (`worker_start_text`).

The file is checked after every edit with the same rules as the handoff. `worker_required` (Task, Result) may not be `none`. There is no size limit: the file is where the long text belongs.

## clean-worker reply

```text
File: <absolute path of the result file>
<1 to worker_reply_max_lines lines, at most worker_reply_max_chars characters in total>
```

`check_reply` runs at PreToolUse of `SubagentHandback` (the report is `tool_input.message`; a bad report is denied) and otherwise at `SubagentStop`. It checks:
- the `File:` line;
- that the path is absolute, exists and is the file the plugin created;
- that the file is valid;
- the summary limits.

If the reply is not valid, the agent is kept running with `invalid_reply_text` (SubagentStop `decision: block`). After `validate_retries` attempts, you get `gave_up_text`.

## Settings report

`/cache-cliff:settings` runs `cache_cliff.py settings`. The output is:
- a line on precedence;
- a blank line;
- a table `| Setting | Value | Source |` with one row per setting, in the order of `DEFAULTS`, with values as JSON cut to 80 characters;
- then, if any, `**Ignored, not valid:**` and one line per problem.

## Gain report

`/cache-cliff:gain [days]` runs `cache_cliff.py gain [days]` and sums the [ledger](#ledger):

```text
cache-cliff gain since 2026-12-15, 12 sessions (list prices, cache write + reads until compaction):
- trimmed 31 Bash outputs, 412,880 characters kept out of the context: saved $9.41
- its own texts (rule, hints, stats lines): 640 texts, 98,200 characters: cost $1.12
cache-cliff paid off by $8.29 (≈ ₪27.52)
Not counted: moving to a fresh session after a hint, and the re-reads a trim may cause.
```

A row's dollars = characters / `chars_per_token` × (5-minute cache write + cache read × the main-chain model calls after it, up to the next compaction), at the list prices of the model of those calls. The calls are counted from the session's transcript when the report runs; a session without a transcript counts the write only and gets one more line.

## Settings file (`cache-cliff.json`)

- A JSON object; see [schemas/cache-cliff.schema.json](../schemas/cache-cliff.schema.json).
- The schema is generated from `DEFAULTS` by `cache_cliff.py schema`; a test keeps them equal.
- On every load, each value from a file, plugin option or `CACHE_CLIFF_*` variable is checked by `config_problems`. It must be:
  - a known key;
  - the right type;
  - one of the allowed values (`show_to`, `surface`, `stats_in_reply`, `stats_style`, `project_handoff`, `worker_model_default`, `worker_model_min`, `worker_model_max`, and each item of `stats_parts`);
  - not negative;
  - for `stats_texts`, only known keys.
- An invalid value is ignored, and the default or the next source is kept.
- Every problem is shown at session start (`config_error_text`) and in `/cache-cliff:settings`. For example:

```text
cache-cliff: settings ignored: ~/.claude/cache-cliff.json: "show_to" must be one of user, model, both, auto (got "stop")
```

## Log file line

With `log_file` set, there is one line per prompt. The format is fixed so the line can be parsed:

```text
2026-12-14T09:20:00Z cli measured C=355000 S=30000 miss=0.005 ttl=60 pause=2m model=claude-opus-5-5 stay=$0.8500 fresh=$0.3400 unsized=0 hint=1
```

Skipped prompts:
- `<surface> measured C=<n> waiting for <need> calls to measure miss (have <n>)`;
- `<surface> no transcript; estimate off`;
- `<surface> no transcript; estimate needs chars_per_token`;
- `<surface> no transcript, nothing counted yet`.

## Ledger

With `ledger` on, `<state_dir>/ledger.sqlite` has one table, `events (ts REAL, sid TEXT, transcript TEXT, kind TEXT, chars INTEGER)`: `kind` is `trim` (characters a trim kept out of the context) or `added` (characters of a hook output the model reads: `additionalContext`, `permissionDecisionReason`, a block `reason`). A failed write is skipped silently. Delete the file to start over.

## State file

`<state_dir>/<session id>.json` is a JSON object, written atomically through a `.tmp` file. It is internal: its keys may change between versions.

## Hook JSON output

Every hook prints through `emit(event, output)`. Before printing, `hook_output_problems` checks the output against the documented shape for that event ([hooks reference](https://code.claude.com/docs/en/hooks)):
- **Top level:** only `systemMessage`, `decision`, `reason` and `hookSpecificOutput`. Each text must be non-empty.
- **`decision`:** only `"block"`, always with a `reason`, and only for UserPromptSubmit, PostToolUse, Stop and SubagentStop.
- **`hookSpecificOutput.hookEventName`:** must equal the event.
- **Other `hookSpecificOutput` fields allowed per event:**
  - SessionStart, UserPromptSubmit, SubagentStart: `additionalContext`;
  - PostToolUse: `additionalContext`, `updatedToolOutput`;
  - PreToolUse: `permissionDecision` (`allow`, `deny` or `ask`, always with `permissionDecisionReason`) and `updatedInput` (a non-empty object);
  - Stop, SubagentStop: none.
- **`updatedToolOutput`:** must keep the Bash shape, with `stdout` and `stderr` as text ("The value must match the tool's output shape").

A malformed output is never printed. You get `format_error_text` naming the event instead.
