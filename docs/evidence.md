# Evidence: measurements and live checks

Every number cache-cliff uses has one of three sources:
- an Anthropic document, linked and quoted;
- a measurement from your own session's transcript;
- a setting you chose.

This page records the checks behind the features. All local runs were on macOS with Claude Code, Haiku 5.5 (`claude-haiku-5-5`) and Anthropic list prices. The Claude Projects observations come from cloud threads, as their sections say. The installed copy of the plugin was disabled during each run and re-enabled after. Anything not checked is marked **not verified**.

## Image tokens (2026-12-14)

- **Rule:** `⌈w/28⌉ × ⌈h/28⌉` visual tokens after the reference resize ([vision docs](https://platform.claude.com/docs/en/build-with-claude/vision)).
- **Run:** `claude -p '<read .claude-plugin/icon.png once>' --model claude-haiku-5-5 --allowedTools Read --strict-mcp-config --settings '{"disableAllHooks":true}'`. Each run read one PNG: 1024×1024 or 28×28.
- **Measure:** the growth in context between the call before Read and the call after it, minus the model's own output before Read. A 1024×1024 PNG gave 1,450 tokens; a 28×28 PNG gave 82. The difference is **1,368** = 37 × 37 − 1 × 1, an exact match. The tool-result wrapper is 81 tokens.
- **Cost:** $0.0058.
- Runs with MCP servers or hooks on were noisy, by thousands of tokens: Claude Code inserts server and hook messages between calls.

## Output trimming (`trim_big_output`)

The setting uses PostToolUse `updatedToolOutput`, which "Replaces the tool's output with the provided value before it is sent to Claude" ([hooks](https://code.claude.com/docs/en/hooks#posttooluse-decision-control)).

| Date | Command | Result | Cost |
|---|---|---|---|
| 2026-12-14 | `seq 1 20000` (106 KB) | Claude Code had already saved the output itself (`persistedOutputPath`). The hook received only 30,000 characters, so its own copy was incomplete. Fixed: such results are now left alone. Per [output limits](https://code.claude.com/docs/en/tools-reference#output-limits), past ~30,000 characters Claude gets "the path of a file saved to the session directory… plus a preview of up to 2,000 characters" | $0.0141 (with the clean-worker check) |
| 2026-12-14 | `seq 1 4000` (18,892 characters) | Claude saw the head, the tail and `[cache-cliff: 15,892 of 18,892 characters omitted. Full output: …]`. The saved file was complete | $0.0057 |

## clean-worker agent (2026-12-14)

- **Task:** "Write the integers from 1 to 50…".
- **Result:** Claude started `cache-cliff:clean-worker`. The agent's reply was two lines: `File: /tmp/cclive/work/integers_1_to_50.txt` and a one-line summary. The file had 50 lines. The subagent's meta file records `agentType: cache-cliff:clean-worker`.
- **Cost:** included in the $0.0141 above.
- `omitClaudeMd: true` was added after this run. Its effect is **not verified**.

## Live check: clean-worker and handoff (2026-12-14, 12:38 Israel time)

- **Runs:** two `claude -p` calls in an empty folder, `--plugin-dir` this checkout, `--model claude-haiku-5-5`, `--strict-mcp-config`, the installed plugin disabled per run with `--settings '{"enabledPlugins":{"cache-cliff@cache-cliff":false}}'`, `--max-budget-usd 0.03` each. Run 1: "use cache-cliff:clean-worker once" on a 3-line file. Run 2: `/cache-cliff:handoff` with `--resume` of the same session.
- **Cost:** $0.00648 + $0.01249 = **$0.0190** (`total_cost_usd` of each run).
- **clean-worker: passed.** The reply was `File: <path>` plus 3 lines; `check_reply` and `validate_doc` found no problems.
- **handoff: passed.** A new `handoff-2026-12-14-1238-2d0ac79e.md` and `handoff-latest.md` were written, byte-identical; `validate_doc` found no problems.
- **Finding 1:** the handoff reply was not a bare path. Line 1 was `/Users/…/cache-cliff/... no: the file is at <path>`. Nothing checked the reply. Fixed: `check_handoff_reply` at Stop (see [formats](formats.md#handoff-reply)).
- **Finding 2:** the log's first entry of run 2 said `est … model=claude-opus-5-5`. Measured cause: at the resumed session's first UserPromptSubmit the transcript had no assistant calls yet, so `decide` took the no-transcript branch, which used `default_model`. SessionStart and UserPromptSubmit payloads carry no `model` (the 2026-12-14 recordings); PostToolUse and Stop do. Fixed: the model from those payloads is kept in the session state; without one the log says `model=unknown`.

## clean-worker through SubagentHandback (2026-12-14, 12:40 Israel time)

Source: the session that ran it (session `33add8e2`), as reported to this one; not re-measured here.
- clean-worker on Haiku 5.5 passed; cost $0.0113.
- The report came through the `SubagentHandback` tool (its `message` input), so `last_assistant_message` was empty at SubagentStop. The reply is now checked at PreToolUse of `SubagentHandback`.
- The clean-worker context still had the git status snapshot and the MCP server instructions (including the user's own MCP servers).

## Strict mode (`on_hint: strict`)

The setting uses the documented `UserPromptSubmit` decision:
- `"block"` "rejects the prompt";
- `reason` is "Shown to the user… Not added to context";
- "the block message shown to the user ends with `Original prompt:` and the submitted prompt" ([hooks](https://code.claude.com/docs/en/hooks#userpromptsubmit-decision-control)).

Covered by end-to-end tests of the real hook command. Behaviour in a live interactive session: **not verified**.

## Write and Edit output (`echo_tools`)

Observed on 2026-12-14 in this author's Claude Code session:
- The PostToolUse hook saw a 13,286-character Write result and nudged.
- Claude, however, received only the line "File created successfully at: <path>" as the tool result.

So the hook payload's `tool_response` for Write echoes the file, but the model does not see it again. The file content is already in the context once, as the tool input. cache-cliff now counts only the input for `echo_tools` (Write, Edit, MultiEdit, NotebookEdit) and does not nudge on them. Test: `tests/test_e2e.py` `EchoTools`.

**Not verified:** the exact `tool_response` shape for Edit, MultiEdit and NotebookEdit. They are listed because they write files the same way.

## Claude Projects threads (2026-12-14, reported by the project's cloud thread)

Source: the cloud thread of the author's Claude Project, about 12:20 Israel time. The thread reported these facts; they were not reproduced from this machine.
- The plugin is loaded in project threads. The thread's container has `/root/.claude/plugins/synced/<org>_<id>/cache-cliff` and `cache-cliff~g2`. The agent `cache-cliff:clean-worker` and the skills `cache-cliff:handoff` and `cache-cliff:settings` were in the thread's tool lists.
- The UserPromptSubmit hook gave the model an ESTIMATE hint: "Each step re-reads 208,606 tokens (ESTIMATE, no transcript here: 1.168 × (78,071 start tokens + …) … 41.7% of the 500,000 tokens where Claude Code compacts (CLAUDE_CODE_AUTO_COMPACT_WINDOW))".
- So the cloud environment sets `CLAUDE_CODE_AUTO_COMPACT_WINDOW=500000`. That is not the 400K `auto` default, and the plugin read it correctly.
- The hint went to the model only (`show_to` is `model` in Projects), so the user saw nothing. That is as designed.

At the time of this report the synced plugin version did not have the stats line yet. Whether a Stop-hook `systemMessage` (the stats line) is shown to the user in the project chat was measured later: see [Stats line](#stats-line).

## Stats line

- It is the Stop hook's `systemMessage`: "Warning message shown to the user" ([hooks](https://code.claude.com/docs/en/hooks#json-output)).
- It was computed offline on a real transcript. Seen in a live interactive session: **not verified**. `claude -p` does not print it.
- Shown in cloud sessions: **not verified**.
- **2026-12-14, claude.ai Projects thread (Claude desktop app, macOS):** the Stop-hook stats line (`systemMessage`) is **not visible** to the user under the assistant reply. Source: the author's screenshot and answer in the project thread, 12:39 Israel time. Cause **not verified**: the Projects UI may not render `systemMessage`, or the Stop hook may not fire in the cloud session.
- **Cause found in the code (2026-12-14):** `stats_line()` returned `None` whenever there was no transcript, and Projects threads have no transcript (their hint says it is an estimate without a transcript, as reported by the project thread). So the line could not appear there, whatever the UI does. Fixed: without a transcript the line is built from the same estimate as the hint (`estimate_without_transcript`) and starts with `ESTIMATE (no transcript)`; it has no turn or session cost. Measured later the same day (v0.2.2): the Stop hook ran (`stop` logged at 11:23:32Z) and its line was not shown under the reply, so the Projects UI does not render a Stop `systemMessage`. Since 0.2.3 Claude adds the line to its reply instead (`stats_in_reply`), and Projects shows it there (seen live 2026-12-14).

## Compaction point

- **Claude Code 2.1.334:** "Changed auto-compact's per-model auto setting to near 400K on most current 1M models" ([changelog](https://code.claude.com/docs/en/changelog)).
- "On `auto` at 400K, compaction runs at about 367K tokens" ([model config](https://code.claude.com/docs/en/model-config#compaction-near-400k-on-a-1m-model)).
- The docs also say a session may run past 400K "in some cases". The plugin cannot see that: **not verified**.
- Project threads "don't use the size saved to your account" (same page).

**Measured in a Claude Projects thread (2026-12-14, `get_session` of the thread, `external_metadata`):**

| Field | Value |
|---|---|
| Environment | `CLAUDE_CODE_AUTO_COMPACT_WINDOW=500000`, `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE=80` |
| `autocompact_state` | `effective_window` 480,000, `threshold` 384,000, `source` env |
| `context_usage` | `max_tokens` 500,000, `used_tokens` 89,948 (read after a compaction; not updated afterwards, see below) |

- 384,000 = 80% × (500,000 − 20,000). The plugin used to show the point as 500K, so it ignored the override. It now applies it (`COMPACT_OUTPUT_RESERVE` 20,000).
- That thread compacted while its stats line read `Est. 297K/500K`. The real context then was at least 384,000, so the estimate was at least 23% low.
- `used_tokens` is not live. It stayed at 89,948 in three reads (11:55, 11:58 and 12:03 UTC), and `usage.cost_usd` stayed at 25.82, while the thread added tens of thousands of tokens of tool output. Which moment the 89,948 describes is **not verified**, so it cannot calibrate the estimate.
- One point, a lower bound, is too few to recalibrate `estimate_start_tokens` or `chars_per_token`. **Not verified.**
- Hooks in Projects get `model` and `context_window.context_window_size` (1,000,000) in their input, but not the used tokens (payload logged 2026-12-14). Only the thread itself sees `used_tokens`, through `get_session`.
- The documented live source, the status line input (`context_window.current_usage`, `used_percentage`), is not available there either: a `statusLine` command added to `~/.claude/settings.json` in a Projects thread was not run over three turns (2026-12-14).
- `PostCompact` gets `compact_summary` ([hooks](https://code.claude.com/docs/en/hooks#postcompact-input)). The plugin now restarts the estimate from that text.

## Savings replay (2026-12-14, offline, no model calls)

- **Method:** `scripts/dev/replay.py` (commit e6ba10d, `--unpriced drop`) replays `scripts/cache_cliff.py` over the author's 1,070 local Claude Code sessions (`~/.claude/projects/*/*.jsonl`, 2026-10-06 to 2026-12-14) with default settings. Hints are decided as `decide()` does (`min_context_tokens`, `min_saving_pct`, `remind_every_tokens`). At each hint, the replay assumes the user moved to a fresh session. Idle time is measured from the last model call. Calls a transcript repeats (same uuid or message id) are counted once.
- **Counterfactual:** after the switch, later calls read `C − (S + H)` fewer cached tokens. The first call after the switch writes `S + H`. Output is the same on both sides. Each call is priced at the tier of its own prompt. With `on_hint: remind` (default) the hint turn runs in the old session on both sides, and the fresh side also pays one turn to write the handoff.
- **Result, default settings (`on_hint: remind`):** 56 sessions with a hint, 69 hints. Following every hint saves $99.37 of $330.95, 30.0% of the spend after the first hint. 15 sessions cost more, $2.81 in total. Per session with at least $1 after the first hint (30): median −18.7%. Per hint, the next 10 calls (65 hints with calls after them): median $0; 13 saved, 24 saved nothing, 28 cost more, $6.42 in total.
- **Result, `on_hint: strict`:** 170 sessions, 244 hints. Saves $347.31 of $1,029.60, 33.7%. 17 sessions cost more, $3.24. Per session with at least $1 (125): median −29.8%. Per hint (235 with calls after them): median −26.9%. More hints here, because an expired cache counts only against staying.
- **By model (default settings),** saved / spend after the first hint: Sonnet 5.5 $74.18 / $243.38 (30.5%), Opus 5.5 $24.17 / $82.58 (29.3%), Haiku 5.5 $1.28 / $3.98 (32.3%), Fable 5.1 −$0.27 / $1.02.
- **Unpriced calls:** 54 `<synthetic>` calls (Claude Code's own entries, no usage to price) in 42 sessions are dropped; the rest of their segments is kept. The earlier run skipped those segments whole ($344.51): 50 sessions with a hint, $77.95 of $265.29 (29.4%); strict 156 sessions, 34.0%.
- **Not counted:** 384 subagent transcripts (`*/<session>/subagents/*.jsonl`).
- **Why so few sessions get a hint:** a large context alone is not a reason; the hint needs a fresh session to be at least `min_saving_pct` cheaper, which mostly happens after a pause longer than the cache TTL. By the largest context of any call (input + cache read + cache write, 1,075 transcript files):

| Largest context | Sessions | With a hint (default) |
|---|---|---|
| ≥ 100K | 835 | 56 |
| ≥ 200K | 313 | 37 |
| ≥ 400K | 29 | 26 |
| ≥ 800K | 9 | 9 |

- **Prediction error:** in one session (68b440a4) the hint after 575 minutes idle predicted $0.69 for the next 10 steps; the real calls cost $10.95. With `on_hint: remind` the prediction leaves out the turn's own cold re-write.
- **Caveat:** this models "if the hint had been followed". A fresh session may need a different number of steps.

## Estimate without a transcript

**Question:** can the no-transcript estimate (`estimate_without_transcript`, for Claude Projects) be on by default?

**Method** (2026-12-14, offline, free; `scripts/dev/estimate_eval.py`):
- At each of 8,175 prompts in 771 local Claude Code sessions with enough calls, the estimate `C_est = S + chars / 2.2 + image_tokens` was compared with the real `C` from usage.
- `chars` are counted as the hooks count them.
- `S` was 78,086, the median of the real session starts.
- The same hint rule was applied both ways: the estimate used the median miss rate of 1.3%, the real side its measured miss.

| Measure | Result |
|---|---|
| Context error, absolute | median 15.2%, p90 27.9% |
| Signed median | −14.6% (it underestimates: thinking, system and tool definitions are not seen as text) |
| Hint decision agrees | 85.4% |
| Estimate hints when the real rule would not | 0.5% |
| Estimate misses a real hint | 14.1% |

**Calibration** (`scripts/dev/estimate_eval.py`):
- Sessions were split in two halves by a hash of the session id.
- On the training half (381 sessions): `S` = 78,071 (median), miss = 1.42% (median), and `estimate_calibration` = 1.168 = median of `C_real / C_est`.
- The other half (390 sessions, 4,677 prompts) was used only for checking:

| Test half | Context error, median / p90 | Signed median | Same hint decision | False hints | Missed hints |
|---|---|---|---|---|---|
| Uncalibrated | 15.2% / 28.7% | −14.7% | 85.4% | 0.4% | 14.2% |
| Calibrated (×1.168) | 7.5% / 21.0% | −0.4% | 87.3% | 4.0% | 8.7% |

**Decision:** on by default, calibrated, marked ESTIMATE, with the measured error in the hint.
- Without the estimate, sessions with no transcript get no hint at all.
- These are Claude Code sessions. Project threads were not measured: **not verified**.
- Set your own `chars_per_token`, `estimate_start_tokens`, `estimate_calibration` and `estimate_miss_rate` to match your work.

## Languages

All money and token figures come from the token counts Anthropic returns for each call, so they are exact in any language. The output-diet thresholds are in characters, like Claude Code's own output limits.

Characters per token was measured on 2026-12-14, offline and free, from the author's local transcripts. The script is `scripts/dev/chars_per_token.py`.

- **Pairs:** two consecutive main-conversation model calls with exactly one text tool result between them, at least 2,000 characters long. Pairs with an extra context insert between the calls (hook context, MCP or tool deltas) were dropped.
- **Delta:** `delta = ctx(next) − ctx(previous) − output_tokens(previous)`. That is the result's tokens plus a small wrapper.
- **Language:** the result's letters, at least 85% Cyrillic, Hebrew or Latin.
- **Fit:** a linear fit `delta = a + chars / r` per script.

| Script | Pairs | Median chars/token | Middle half | Linear fit `r` |
|---|---|---|---|---|
| Latin (English; mostly code and tool output) | 7,973 | 2.25 | 2.01–2.46 | 2.29 |
| Cyrillic (Russian) | 252 | 2.16 | 2.01–2.27 | 2.14 |
| Hebrew | 170 | 1.38 | 1.33–1.43 | 1.36 |

Limits of the method:
- Tool results include line numbers, code and markup, so plain prose may differ.
- Each pair includes a small wrapper; the fit's intercept is −16 to 65 tokens.
- The samples come from one person's sessions.

Use these ratios to set the character thresholds per language. For example, `long_output_chars: 3000` is about 1,300 tokens of Russian and about 2,200 tokens of Hebrew.

## Hero image (2026-12-14)

`assets/hero.webp` shows the replay above ([Savings replay](#savings-replay-2026-12-14-offline-no-model-calls), 1,070 of the author's real sessions, Anthropic list prices): the best single session in each mode, among sessions with at least $1 after the first hint. All numbers are estimates of "if the hint had been followed":

- **Up to −50% per session, normal mode (`on_hint: remind`):** $24.92 → $12.38 of the spend after the first hint (session 74e0d430, Sonnet 5.5, 3 hints), the maximum among 30 sessions. Next: −46.2% ($22.27 → $11.98, 46b276d2) and −44.8% ($40.45 → $22.32, 706aab3e, Sonnet 5.5, the most dollars, $18.13).
- **Up to −81% per session, strict mode (`on_hint: strict`):** $2.19 → $0.42, −80.8% (session fc397a26, Sonnet 5.5, 1 hint), the maximum among 125 sessions. Next: −75.5% ($6.79 → $1.66, e16f3be5) and −69.3% ($3.53 → $1.08, 900162b8, Opus 5.5). The most dollars: $31.46 ($73.63 → $42.17, af57eabd, Opus 5.5).
- **Not on the image:** in total, −30.0% after the first hint in normal mode ($99.37 of $330.95, 56 sessions) and −33.7% in strict mode ($347.31 of $1,029.60, 170 sessions); per-session median −18.7% (normal, 30 sessions with ≥ $1) and −29.8% (strict, 125); 15 of 56 sessions cost more in normal mode, $2.81 in total, the largest +$0.79 ($16.11 → $16.90, 68b440a4).
- **README example (not on the image):** session e16f3be5, Sonnet 5.5, 2026-10-06, its first hint, after 163 minutes idle: 875,810 tokens in context, a fresh session of 76,066 + 4,000. Real next 10 calls $4.64, fresh $0.91 (−80%, strict mode); the plugin predicted $4.51 and $0.41. The session ran before Claude Code moved auto-compact to about 400K, so the README example uses a compaction point of 1,000,000.
- **Earlier numbers:** −29% (50 sessions, `<synthetic>` segments skipped) replaced by −30%; −70%, −49% and $32.84 (1,033 sessions) came from a replay that measured idle time from the last transcript line and counted repeated calls twice.
- **Compaction:** the replay splits each session at its real `compact_boundary` entries. A hint's saving stops at the next compaction, and hints start anew after it, as in the plugin. If the fresh session would have avoided that compaction, its cost stays on both sides, so the saving is understated there.
- Not used: the cost of one step after the cache expired (up to 98×, measured) is the price of a miss, not a saving.
- The background picture was generated with Google Gemini; all text is drawn from the data above.

## clean-worker model range (2026-12-14)

- **Runs:** two `claude -p` calls on Haiku 5.5 (`--plugin-dir` this checkout, the installed plugin disabled per run, `--strict-mcp-config`), each asking for one clean-worker call with an out-of-range model.
  1. Asked `fable` with the default range: the hook logged `worker model asked=fable used=opus range=haiku-opus` and returned `updatedInput` with `model: opus`. Claude Code refused the rewritten call: "Auto mode could not check some actions Claude tried, so they did not run: Task. … [auto_mode_unchecked]". The subagent did not start. Cost $0.0055.
  2. Asked `sonnet` with `CACHE_CLIFF_WORKER_MODEL_MAX=haiku` and `--permission-mode acceptEdits`: logged `asked=sonnet used=haiku range=haiku-haiku`; the same `auto_mode_unchecked` refusal. Cost $0.0033.
- **Total:** $0.0088 (`total_cost_usd`). Only `claude-haiku-5-5` appears in the usage of either run: no subagent call was made.
- **Result:** the hook fires on the Agent call and picks the right model, but rewriting the Agent input with `updatedInput` blocks the call in auto mode. The hook now denies the call with the model to use (`worker_model_text`) instead. That the model then calls again with the named model, and the subagent's own usage shows it: **not verified live** (no further paid run).
