# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.2.11] — 2026-12-15

### Changed
- Stats line: the `agents` and `files` parts count the whole session, not only the current turn, so they stay on the line until the session ends; this turn's share shows as `(+N)` (`turn_count`, `short_turn_count`; `{turn}` in `agents` and `files`). Before, an Agent run or a trimmed output showed only in the turn it happened and was gone from the next turn's line.
- A clean-worker Agent call that names no model counts under `worker_model_default` (sonnet by default) instead of `agent`.

## [0.2.10] — 2026-12-15

### Changed
- Bash trimming keeps up to 40 error-like lines from the cut middle, with their line numbers (`trim_signal_lines`, `trim_signal_pattern`), and collapses runs of lines that differ only in digits (`trim_collapse_min`). Offline replay on 1,093 sessions: head + tail alone kept 20% of error-like lines of cut outputs, the new trim 85%.
- Trimming starts above `trim_min_chars` (4,000) instead of `big_tool_output_chars` (10,000); the nudge threshold is unchanged. Commands whose last part reads a file on purpose (`trim_skip_commands`: cat, sed, head, tail, …) are never trimmed.

### Fixed
- `CACHE_CLIFF_LOCAL_PER_USD=3.32` became 3 and `CACHE_CLIFF_MISS_RATE=0.005` became 0: a number from an environment variable or plugin option was cut to an integer when the default is an integer. It now keeps its fraction unless it is a whole number.

### Documentation
- README: the `docs/evidence.md#bash-trim` link now leads to a section (the trim replay on 1,093 sessions: 20% against 85% of error-like lines kept); `stats_parts` lists all 9 parts; `output_dir`, `trim_skip_commands` (`sed`, any flags) and the nudge (a trimmed Bash result gets none) are described as the code works; the formulas use the 0.2.9 model.
- SECURITY.md lists `<state_dir>/ledger.sqlite` (setting `ledger`) and the clean-worker effort and network-command denials. `plugin.json`: the trim description names `trim_min_chars`; new options `trim_min_chars`, `ledger`, `local_currency`.
- how-it-works: `/cache-cliff:gain`, the ledger and the smart trim; `idle` is measured from the last model call.

### Added
- `scripts/dev/trim_replay.py`: offline replay of the shipped trim over transcripts.
- `/cache-cliff:gain [days]`: what trimming saved, what cache-cliff's own texts cost, and the net sum ("cache-cliff paid off by $X"), optionally also in `local_currency` at `local_per_usd`. Each trim and each text the model reads is one row in `<state_dir>/ledger.sqlite` (stdlib `sqlite3`, about 0.5 ms a row; setting `ledger`); dollars are weighted by the later model calls in the transcript when the report runs.
- `scripts/dev/memory_replay.py`: offline measurement of repeated tool output, reads of saved trimmed output and re-reads after compaction. On 1,095 sessions ($5,424 of calls): replacing a repeated result with "same as output #N" would have saved $3.16 ($0.30 of it Bash), and the model went back to a saved trimmed output 3 times, so neither output dedup nor a full-text index over saved output was added.

## [0.2.9] — 2026-12-14

### Removed
- Strict mode: the settings `on_hint` (`remind` or `strict`, formerly `block`), `strict_on` (formerly `block_on`) and `strict_text` (formerly `block_text`). The hint never blocks a prompt now; it always works as `on_hint: remind` did: the hint is shown, your message goes on, and the hint turn runs in this session. Old settings with these names are silently ignored. Reason: after the fix below, which counts the turn that writes the handoff (it runs in the old session and re-reads the whole context, re-written when the cache expired), stopping the prompt saved almost nothing. The replay of 1,076 sessions on 2026-12-14 gave $67.21 (45.3%) for strict mode against $65.03 (41.7%) in normal mode, with more sessions that cost more (12 against 5).

### Fixed
- Strict mode left out the turn that writes the handoff. That turn runs in the old session and reads the whole context, re-written when the cache expired. `costs()` now adds it to the fresh side in strict mode and in the stats line's `next` sums, as remind mode already did, and `replay.py --mode ideal` adds it too. On the README example (875,810 tokens, cache expired) the fresh side goes from $0.41 to $4.21 against $4.56 for staying, so that session no longer gets a hint. An expired cache no longer makes a fresh session look cheaper on its own.
- Cache writes are counted in tokens per step, the same on both sides. Before, the measured miss share was applied to each side's own context, so a fresh session was priced as if it wrote about C/(S+H) times fewer tokens per step. The context also grows by those tokens each step on both sides now.
- The measured miss leaves out re-writes after an idle gap (they are priced as the first step) and uses the latest 20 warm steps.

### Documentation
- Hero image: "Stop paying for a stale cache." now shows two numbers from the replay after the fix above, normal mode only: −43% median per session (11 sessions with at least $1) and −42% in total after the first hint (31 sessions with a hint), instead of the best session (−50%, −81%).
- README and evidence: savings replay re-run after the fix above on 1,076 sessions: $65.03 of $155.84 (41.7%) in 31 sessions. The strict-mode result ($67.21 of $148.24, 45.3%, 30 sessions) is kept in the evidence as history. The README hint example is the normal-mode hint the fixed code gives for the same session (the next 10 calls cost $4.64 either way, so following it saved $0 there). The earlier 30.0% and 33.7% are kept in the evidence as the numbers before the fix.
- The docs no longer describe strict mode; the hook never blocks a prompt (README, how-it-works, formats, SECURITY, pull request template).

## [0.2.8] — 2026-12-14

### Fixed
- No hook ran in 0.2.7: Claude Code refused the whole plugin because `plugin.json` offered an empty option for `worker_model_default` ("userConfig.worker_model_default.options.0: An option cannot be empty"). The option is now `caller` (the caller's model); an empty value in a settings file still works. A test checks every option, and CI runs `claude plugin validate`.

## [0.2.7] — 2026-12-14

### Added
- `worker_effort` (default `medium`): clean-worker's effort as a setting; a call with another effort is sent back with the value to use, like the model.
- Plugin options (`/plugin` → Configure options) for `worker_effort`, `worker_model_default`, `worker_model_min`, `worker_model_max` (Fable only with `fable`), `worker_bash`, `output_dir`, `trim_keep_chars` and `diet_remind_chars`.
- `hint_payoff_now_text`: when a fresh session is cheaper from the next step, the hint says so instead of "pays off after 1 step; if fewer steps are left, staying here is cheaper".

### Documentation
- SECURITY.md lists every file the plugin writes (including trimmed Bash output, which can contain secrets) and every way it can block.
- how-it-works: cache reads are 0.05× input on Opus 5.5 and Sonnet 5.5, 0.025× on Fable 5.2 and 5.1, 0.1× on Haiku 5.5; the break-even example now pays off from step 10.
- README: fixed four links to docs/subagents.md sections.
- Docs match the code: the hint's share of the compaction point, the order in which the compaction point is read (README, how-it-works), `min_saving_pct` in the hint rule, plugin options instead of `/plugin configure`, the example settings file, and the stats line shown in Claude Projects.
- README, evidence and hero image: savings replay re-run on the current code (1,068 sessions, idle from the last model call, repeated calls counted once): 29.4% saved after the first hint with default settings, 34.0% with `on_hint: block`. Replaces −70%, −49% and $32.84. The replay script is now in `scripts/dev/replay.py`.
- README, evidence and hero image: savings replay re-run on the current code (1,068 sessions, idle from the last model call, repeated calls counted once): 29.4% saved after the first hint with default settings, 34.0% with `on_hint: block`. Replaces −70%, −49% and $32.84. The replay script is now in `scripts/dev/replay.py`.

### Changed
- The hint's sums with `on_hint: remind` (the default): this turn runs in the old session anyway, so its cost, a cold re-write included, is no longer counted as a saving. Both sides count the steps after it, and the fresh side pays one more turn here to write the handoff (context re-read warm plus `handoff_tokens` of output). The hint says so (`hint_after_text`, `hint_handoff_turn_text`). Before, a cold-cache hint promised savings the person could not get by following it. With `on_hint: block` the sums are unchanged.
- Stats line in Claude Projects: `cache ≥ 16:30` instead of `cache till 16:30 or later`; new parts `agents` (this turn's Agent calls by model, e.g. `1 haiku, 1 sonnet`) and `files` (Bash outputs cut to a file this turn, e.g. `2 files`), shown only when there were any. During the reply cache-cliff gives Claude the line again with the new counts (`stats_in_reply_update_text`).
- clean-worker runs at `effort: medium`, the Claude Code default of Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5, so it no longer inherits a higher session effort. It also has the Edit tool its instructions name.
- Prices for Fable 5, Opus 5, 4.8, 4.7 and 4.6, Sonnet 5 and Sonnet 4.6 (pricing page, 2026-12-14). A model without a price is still priced as `default_model`, and the hint now says so.

### Fixed
- Idle time is measured from the last model call. It was measured from the last transcript line of any kind, which can be a queue line written just before the prompt, so an expired cache could look warm.
- After a compaction a transcript can re-write earlier history; those copies were read as new calls (wrong fresh-session size and miss rate). Calls seen before the compaction are now skipped.
- With `CLAUDE_CODE_DISABLE_1M_CONTEXT` every compaction setting is capped at 200K, as in Claude Code (before: `CLAUDE_CODE_AUTO_COMPACT_WINDOW=500000` showed 500,000), and a lower `autoCompactWindow` wins over the 200K default.
- The opt-in live test turns off `trim_big_output`, since a trimmed output never nudges.
- `stats_in_reply_text` says to put the line in a plain message (`post_message` in Projects), not in a widget's, card's or question block's text: that text is only a preview (2026-12-14: a thread that ended its turns with a question block never showed the line).
- A Projects thread's first turn (`<wake reason="spawn">`, the coordinator's task with the person's messages) now gets the stats line too; it was treated as a non-human wake.

## [0.2.6] — 2026-12-14

### Added
- `project_handoff` (default `self`): in Claude Projects, when the hint fires and the task is long, Claude moves the work to a new thread by itself: handoff, a request to the project's coordinator for "<title>, part N", one line to the person, and it closes the old thread (`advice_project_self`). `advise` keeps the old advice-only text.

### Documentation
- README: "Claude Projects: do I need project instructions?" No; optional text for projects with their own rules on closing threads.

### Fixed
- Without a transcript (Claude Projects) the cache TTL was assumed to be 5 minutes, the API default. Claude Code requests the 1-hour TTL for the main conversation on a Claude subscription within plan usage ([prompt caching](https://code.claude.com/docs/en/prompt-caching#which-ttl-each-request-gets)), and Projects threads run on the person's subscription, so the estimate now uses 60 minutes. With an API key or usage credits, set `cache_ttl_minutes: 5`. Not measured in Projects: no transcript there shows the cache writes.
- The stats line added to the reply (`stats_in_reply`, Claude Projects) showed "cache till 14:40" and the warm price, but it is made at the prompt and read after the reply, minutes later (2026-12-14: made at 14:35, read at 14:47). With a 1-hour TTL it now shows the earliest expiry, "cache till 16:02 or later" (prompt time + TTL; each call in the reply renews the cache; keys `short_cache_from`, `cache_from`). With a 5-minute TTL it shows "cache 5 min, then cold" (keys `short_cache_ttl`, `cache_ttl`) and prices the next steps with a cold first step. The Stop hook line in the terminal still shows the clock time.
- The hint said "pays off after 1 steps"; `hint_payoff_text` now has `{steps}` (step or steps).

## [0.2.5] — 2026-12-14

### Added
- The hint says after how many steps a fresh session pays off (`hint_payoff_text`), so Claude can stay when less work is left. Formula in [how it works](docs/how-it-works.md#break-even-steps). In the replay, 21 of 81 hinted sessions would have cost more because the work ended before that point.

### Documentation
- Hero image and README: the per-session maximum is −49% (Haiku 5.5, $2.10 → $1.07), not −46%; median −14%; the worst case is explained (the work ended before the switch paid off). README savings now use the same v0.2.4 replay: $151.64 (27.8%) over 1,033 sessions.

## [0.2.4] — 2026-12-14

### Added
- Stats line shows `compacted` for your first `compacted_label_turns` (default 3) messages after a compaction.
- `PostCompact` hook: after a compaction the estimate (Claude Projects) counts the real summary text instead of starting from the generic `estimate_start_tokens` alone.

### Fixed
- The compaction point now honours `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE`. Claude Projects threads set it to 80, so they compact at 384K of a 500K window, not at 500K (measured with `get_session`: `effective_window` 480,000, `threshold` 384,000).

## [0.2.3] — 2026-12-14

### Fixed
- Projects: the stats line is given only for a person's message, not for turns started by a GitHub event, a schedule or another session's report (2026-12-14: the line repeated on every event).
- `stats_in_reply_text`: the line goes once per turn, at the end of the last message only, followed by a horizontal rule (2026-12-14: a turn with two messages repeated the same line).
- Projects stats line: before the model is known (first prompt) it shows `cost after the first reply` instead of prices for `default_model` (2026-12-14: $0.25 on the first turn, $0.01 on the next, Haiku). The time is marked ` UTC` when no `time_zone` is set and the system runs in UTC.

### Added
- `min_saving_pct` (20): hint only when a fresh session is at least 20% cheaper; before, any saving (even $0.07 of $0.68) triggered it.
- `stats_style` (`auto` = `short` in Projects): `🧗 Est. 92K/500K (18%) · cache till 13:35 · 10 steps $0.01 · new $0.02`.
- `stats_in_reply` (`auto` = on in Claude Projects): at each prompt Claude gets the stats line and ends its reply with it. Projects does not show the Stop hook's `systemMessage`: measured 2026-12-14, the hook ran (`stop` logged at 11:23:32Z, v0.2.2) and its line was not shown under the reply.
- `time_zone`: IANA zone for the cache expiry time in the stats line, also a plugin option; cloud containers run in UTC.

### Documentation
- docs/subagents.md: why clean-worker keeps WebFetch and WebSearch, the read-only residual risk where a proxy adds credentials, and how to deny hosts.

## [0.2.2] — 2026-12-14

### Added
- clean-worker model by difficulty: the session-start rule (`worker_model_rule`) tells Claude to pass `haiku`, `sonnet` or `opus`; a PreToolUse hook on the Agent tool keeps the choice within `worker_model_min`..`worker_model_max` and uses `worker_model_default` (`sonnet`) when none is named, by denying the call once with the model to use (`worker_model_text`); every choice is logged.
- clean-worker Bash is off by default (`worker_bash`): a PreToolUse hook on Bash denies it inside the worker. With `worker_bash: true`, commands that send data out (curl/wget uploads and non-GET methods, `gh` writes, `git push`, ssh/scp/nc, rsync to a remote host) are still denied by a `shlex` parse.
- `worker_rules_file`: a text file of rules added to every clean-worker task at SubagentStart (cut at `worker_rules_max_chars`, a note when the file cannot be read). Example: `examples/worker-rules.md`.
- The hint shows the share of the model's context window in use (sizes from the models overview, setting `context_windows`) and the cache state: warm with minutes left of the TTL, or expired.
- A stats line after every reply (Stop hook `systemMessage`, setting `stats_line`, on by default): context vs window, when the cache expires, this turn's and the session's cost at list prices, and the next-steps sums. Output prices added from the pricing page.
- Context is shown against the point where Claude Code compacts (read from `CLAUDE_CODE_AUTO_COMPACT_WINDOW`, `autoCompactWindow`, `modelSettings`, `CLAUDE_CODE_DISABLE_1M_CONTEXT`, `DISABLE_AUTO_COMPACT`; default `auto` = 400K on 1M models since Claude Code 2.1.334) and against the model window. New setting `compact_window`.
- The stats line counts subagents: how many, of which type, and their cost, from `<session>/subagents/`.
- `clean-worker` sets `omitClaudeMd: true`.
- `/cache-cliff:handoff` creates a new handoff file from `templates/handoff.md` (never overwritten; `handoff_file`, `handoff_latest`), with the frontmatter filled in by the plugin; Claude fills in the sections and the file is checked after every edit. The hint's advice is now the settings `advice_cli` and `advice_project`.
- clean-worker: the result file is created from `templates/worker-result.md` at SubagentStart and checked after every edit; the reply (`File: <path>` + at most 5 lines) is checked at SubagentStop.
- Every user-facing text, size and format is a setting (hint pieces, nudge, block text, rule, worker note, trim marker and sizes, stats and status line parts and texts, time and money format, compaction defaults, state folder). docs/formats.md documents each format; golden tests assert each; `checked()` refuses to emit a malformed output.
- `schemas/cache-cliff.schema.json`; settings from files, plugin options and environment are validated on load, invalid ones are ignored and reported at session start and in `/cache-cliff:settings`.
- Every hook output goes through `emit`, which checks it against the documented hook output shape before printing; the settings report and the handoff instruction are checked too.
- `/cache-cliff:handoff`: the reply is checked at Stop (bare path of the new file, then the Next step line; `invalid_handoff_reply_text`), after a live run where line 1 was not a bare path.
- clean-worker: the report is also checked at PreToolUse of `SubagentHandback`, where newer Claude Code passes it; SubagentStop skips a report already checked there.
- `echo_tools`: Write/Edit output is no longer counted or nudged (Claude sees only a short confirmation).
- docs/how-it-works.md (every formula and its source), docs/evidence.md (measurements), docs/subagents.md.
- `/cache-cliff:settings` shows every setting, its value and its source; plugin options are also read from `pluginConfigs` in `~/.claude/settings.json`.
- `trim_big_output` is now on by default. Everything is on by default except blocking.
- The no-transcript estimate (Projects) is on by default with measured inputs: `chars_per_token` 2.2, `estimate_start_tokens`, `estimate_calibration` 1.168, `estimate_miss_rate`. On held-out sessions: error median 7.5%, p90 21%; same hint decision 87.3% (docs/evidence.md).
- `cache_cliff.py statusline`: one status line with context vs window, cache state and both sums.
- `trim_big_output`: a Bash result above `big_tool_output_chars` is saved whole to a file; Claude sees its start, end and the path (documented `updatedToolOutput`).
- Plugin subagent `cache-cliff:clean-worker`: does a self-contained task with no conversation history, saves the full result in `work_dir` and returns only the path and a short summary. The session-start rule mentions it.
- `on_hint: block` stops the message that triggers a hint, once, and shows the hint with your original message; resend it to continue. `block_on: cache_expired` blocks only when the cache expired after an idle break. Default stays `remind`.
- Price for Claude Fable 5.1 (input $10, 5m write $12.50, 1h write $20, cache hit $0.25 per MTok, from the pricing page, checked 2026-12-14).

### Fixed
- The stats line was never shown without a transcript (claude.ai project threads): `stats_line()` returned nothing there. It is now built from the hint's estimate and starts with `ESTIMATE (no transcript)` (setting `estimate_without_transcript`).
- The no-transcript estimate logged and priced `default_model` (claude-opus-5-5) for a session on another model, e.g. at a resumed session's first prompt. The model is now taken from PostToolUse and Stop payloads; without one it is shown as `unknown`.

## 0.2.1 — not released (merged into 0.2.2)

Every number in the plugin is now documented by Anthropic, measured from your session, or your own setting. Nothing is rounded or guessed.

### Changed
- Images count by Anthropic's rule: `⌈w/28⌉ × ⌈h/28⌉` visual tokens after the reference resize to the high-resolution tier limits (2,576 px edge, 4,784 tokens). Settings: `image_patch_px`, `image_max_edge`, `image_max_visual_tokens`.
- Haiku 5.5 is priced by prompt-length tier (above 100,000 tokens); staying and moving are each priced at their own tier. New `price_multiplier` for regional pricing; `prices` accepts tiers.
- The cache miss rate is only measured: no hint until the session has `miss_rate_min_calls` model calls. The fixed fallback (`miss_rate_fallback`) is removed.
- Sessions without a transcript (Claude Projects) get no break-even hint unless you turn on `estimate_without_transcript` with your own `chars_per_token` and `fresh_start_tokens`; that hint is marked ESTIMATE. The invented per-surface fallbacks are removed.
- Hints and nudges show exact numbers instead of rounded ones.
- New settings `miss_rate_min_calls` and `reset_ratio`.

### Fixed
- Claude Desktop could not sync the plugin ("found nested: tests/live/recorder/.claude-plugin/plugin.json"). The dev recorder is now built outside the repository by `scripts/dev/make_recorder.py`, and a test keeps the repository to a single plugin manifest.
- Images and other attachments (for example a screenshot opened with Read) were counted by the length of their base64, which raised a false output-diet nudge and inflated the estimate. Attachments are now detected by file signature; images count in visual tokens, other attachments (PDF) are counted apart and named, never guessed. Images never trigger the output-diet nudge.

### Added
- End-to-end tests that run the hook commands exactly as `hooks/hooks.json` declares them and replay whole sessions from `tests/fixtures/`.
- `scripts/dev/redact.py` and a dev-only recorder plugin to turn real sessions into text-free fixtures.
- Opt-in live test against the real `claude` CLI (`CACHE_CLIFF_LIVE=1`).

## [0.2.0] — 2026-12-14

### Added
- Output diet: a session-start rule (long answers and output go to a file, the chat gets a summary and the path) and a one-line nudge after a big tool result. Settings: `output_diet`, `long_output_chars`, `big_tool_output_chars`, `diet_remind_chars`, `search_tool`, `diet_ignore_tools`, `diet_rule`.
- Boolean and list values from environment variables.

### Changed
- `SessionStart` hook now runs on every source; it restarts the count only after compact or clear.

## [0.1.0] — 2026-12-14

### Added
- `UserPromptSubmit` hook that estimates whether continuing a long session costs more than a fresh one, using prompt-cache prices.
- Measures context size, fresh-session size, cache miss rate and cache TTL from your own session transcript; resets after `/compact`.
- Prices for Opus 5.5, Sonnet 5.5, Haiku 5.5 and Fable 5.2, with per-model overrides.
- Settings via `/config` (plugin options), `~/.claude/cache-cliff.json`, project `.claude/cache-cliff.json` or `CACHE_CLIFF_*` environment variables.
- Works in Claude Projects threads and other sessions without a transcript: estimates the context from characters counted on `PostToolUse`, `Stop` and the prompt, restarts the count on `SessionStart` (compact/clear), and suggests continuing in a new thread instead of `/compact`.
- `surface`, `show_to: auto` and `chars_per_token` settings.
- Plugin icon, marketplace manifest and one-command install.

[Unreleased]: https://github.com/igor-markin/cache-cliff/compare/v0.2.11...HEAD
[0.2.11]: https://github.com/igor-markin/cache-cliff/compare/v0.2.10...v0.2.11
[0.2.10]: https://github.com/igor-markin/cache-cliff/compare/v0.2.9...v0.2.10
[0.2.9]: https://github.com/igor-markin/cache-cliff/compare/v0.2.8...v0.2.9
[0.2.8]: https://github.com/igor-markin/cache-cliff/compare/v0.2.7...v0.2.8
[0.2.7]: https://github.com/igor-markin/cache-cliff/compare/v0.2.6...v0.2.7
[0.2.6]: https://github.com/igor-markin/cache-cliff/compare/v0.2.5...v0.2.6
[0.2.5]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.2.5
[0.2.4]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.2.4
[0.2.3]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.2.3
[0.2.2]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.2.2
[0.2.0]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.2.0
[0.1.0]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.1.0
