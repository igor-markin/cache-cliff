# Subagents: what they inherit, by chat type and by built-in agent (checked 2026-12-14)

Sources:
- SA: https://code.claude.com/docs/en/sub-agents
- PJ: https://code.claude.com/docs/en/claude-projects
- PS: https://claude.com/docs/plugins/platform-support

## 1. What a subagent starts with (Claude Code, any surface where it runs)

SA, "What loads at startup":
> Each subagent starts with a fresh, isolated context window. It doesn't see your conversation history, the skills you've already invoked, or the files Claude has already read.

A non-fork subagent gets the following (all from SA):

| What | Gets it? | Doc |
|---|---|---|
| Conversation history | no | "doesn't see your conversation history" |
| Claude Code system prompt | no, its own instead | "the agent's own prompt plus environment details that Claude Code appends, not the Claude Code system prompt" |
| Task message from the parent | yes | "the delegation prompt Claude writes" |
| CLAUDE.md (user, project, local) | yes, unless `omitClaudeMd: true`; Explore, Plan and web-fetch skip it | "every level of the CLAUDE.md hierarchy the main conversation loads" |
| Managed policy CLAUDE.md | yes, always | "loads only the managed policy…" |
| Git status snapshot | yes, inside a repository; Explore and Plan skip it | "a snapshot Claude Code reads from your repository" |
| Skills | only those named in its `skills` field; it can still call others through the Skill tool | "Preloaded skills" |
| MCP tools | inherits the main conversation's | "Subagents inherit the built-in tools and MCP tools available in the main conversation, narrowed by two filters" |
| Output style | no | "your output style doesn't shape its responses" |
| Hooks from settings and plugins | yes | "Hooks on tool events from settings files, managed policy settings, and plugins all apply inside subagents" |
| Fork (special mode) | inherits the whole conversation | "a fork, which inherits the parent conversation instead of starting fresh" |

Back to the parent: only the subagent's final report. Its own tool calls stay in its own transcript, `<session>/subagents/agent-*.jsonl`. This was seen in the live run of 2026-12-14; the fork wording in SA says the same: "only its final result comes back".

cache-cliff:clean-worker: `omitClaudeMd: true`, `effort: medium` (the Claude Code default of the current models, so a higher session effort is not inherited), tools Read/Grep/Glob/Bash/Write/Edit/WebFetch/WebSearch, no SendMessage, so no sibling roster.
- It still gets: its own system prompt plus environment details, the task, managed policy CLAUDE.md, a git status snapshot inside a repository, MCP tools, and plugin hooks.
- A plugin agent cannot set `hooks`, `mcpServers` or `permissionMode`: "ignored when loading agents from a plugin" (SA).

## 2. By chat type

| Chat type | Plugin subagents load? | What they inherit | Source / status |
|---|---|---|---|
| Claude Code CLI (terminal, IDE) | yes | as in section 1 | SA; checked live 2026-12-14: clean-worker ran and returned the path and a summary |
| Claude Desktop, Code tab | yes, same engine and `~/.claude` | as in section 1 | PS: Claude Code "Loads"; not checked live |
| Cloud sessions (claude.ai/code) | yes, from plugins enabled on your claude.ai account | as in section 1; repository CLAUDE.md is loaded | PJ: "enable them for your claude.ai account… and the cloud threads that Claude starts load them"; not checked |
| Claude project threads (cloud) | as cloud sessions; repository agents also load | as in section 1. Repository `.claude/settings.json` hooks and `env` are not applied | PJ: "Cloud threads can load each repository's skills, agents, and commands"; "Hooks in .claude/settings.json: Not run". Whether plugin hooks run: not stated, not checked |
| Project thread run on your computer (Remote Control) | yes, from your machine | as in section 1 | PJ: "uses what's installed there"; this session runs that way |
| Cowork | yes | not detailed in the docs | PS: Agents "Loads"; not checked |
| claude.ai chat | no | — | PS: "Ignored, except in a conversation with the unified Claude experience" |

## 3. Built-in agents (SA, "Built-in subagents")

All built-in agents: "Each inherits the parent conversation's permission rules; most run with a restricted tool set." All are non-fork: no conversation history, final report only.

| Agent | What it does | Default model | Tools | CLAUDE.md and git status |
|---|---|---|---|---|
| Explore | "file discovery, code search, codebase exploration"; Claude picks "**quick**", "**medium**" or "**very thorough**" | the parent's model; "When the parent conversation runs Fable, Explore runs on Opus or stays on Fable, based on how you connect": Opus with a Claude subscription, a Console account or an LLM gateway; Fable on Bedrock, Agent Platform, Foundry, Claude Platform on AWS or a Claude apps gateway | "includes Bash and MCP tools; excludes Edit, Write, and NotebookEdit" | skipped ("start without your CLAUDE.md files and the git status snapshot") |
| Plan | "designing implementation plans" in plan mode | the parent's | same as Explore | skipped |
| general-purpose | "complex research, multi-step operations, code modifications" | the parent's | "every tool available to subagents" | loaded |
| claude | catch-all "When a task doesn't fit a more specialized agent"; also the default agent of a background session | "None of its own; follows the model order" | every tool available to subagents | loaded (not stated otherwise) |
| statusline-setup | runs on `/statusline` | Sonnet | not listed | not stated |
| claude-code-guide | questions about Claude Code | Haiku | not listed | not stated |
| web-fetch | reads web pages where enabled | Haiku, or the parent's model when it can't use Haiku | WebFetch | skipped ("The built-in Explore, Plan, and web-fetch agents skip this") |

Turning them off:
- `CLAUDE_CODE_DISABLE_EXPLORE_PLAN_AGENTS=1` removes Explore and Plan.
- A deny rule removes a single agent.
- `Agent` in `permissions.deny` removes all of them.

## 4. Explore compared with cache-cliff:clean-worker

| | Explore | cache-cliff:clean-worker |
|---|---|---|
| Conversation history | none (SA: non-fork) | none |
| CLAUDE.md, git status | skipped (SA) | CLAUDE.md skipped (`omitClaudeMd: true`); git status snapshot: inherited, not measured |
| Writes files | no: "excludes Edit, Write, and NotebookEdit" (SA) | yes: its result file only, by its instructions |
| What reaches the main context | the whole final report (SA: "final report only") | `File: <path>` plus at most 5 lines and 600 characters, checked by cache-cliff at PreToolUse of `SubagentHandback`, or at SubagentStop ([formats](formats.md#clean-worker-reply)) |
| Plugin hooks inside it | yes: "Hooks from settings files, managed policy settings, and plugins also run inside subagents" ([hooks](https://code.claude.com/docs/en/hooks)) | yes, the same |

**Seen live (2026-12-14, Haiku 5.5):** a running clean-worker still gets the git status snapshot and the MCP server instructions; `omitClaudeMd` does not remove them ([evidence](evidence.md#clean-worker-through-subagenthandback-2026-12-14-1240-israel-time)). **Not verified:** how many tokens its system prompt takes.

## 5. clean-worker model

`cache-cliff:clean-worker` has no `model:` of its own, so by default it runs on the caller's model. cache-cliff makes the choice explicit and bounded:

1. **Rule:** the session-start rule (`worker_model_rule`, after `worker_note`) tells Claude to pass the Agent tool's `model` by difficulty: `haiku` to find, extract, reformat or count; `sonnet` for research, reviews, analysis and ordinary code; `opus` for architecture, hard reasoning and disputed decisions.
2. **Range:** a PreToolUse hook on the Agent tool (matcher `Agent|Task`) looks only at calls with `subagent_type: cache-cliff:clean-worker`. No model → `worker_model_default` (`sonnet`). A model below `worker_model_min` (`haiku`) or above `worker_model_max` (`opus`) is moved to that bound. The hook denies the call (`permissionDecision: deny`, [hooks: PreToolUse decision control](https://code.claude.com/docs/en/hooks#pretooluse-decision-control)) with `worker_model_text`, which names the model to use, and Claude calls again with it. After `validate_retries` denials for the same model the call goes through as asked. Every choice is written to `log_file` as `worker model asked=… used=… range=…`.
   - Why not `updatedInput`: in a live run on 2026-12-14 the rewritten Agent input was refused by auto mode (`auto_mode_unchecked`) and the subagent did not start ([evidence](evidence.md#clean-worker-model-range-2026-12-14)).
   - Cost: a denied call costs Claude one more short step.
3. **Order** (cheapest first, by list prices): haiku < sonnet < opus < fable. Full model ids are matched by family (`claude-opus-5-5` → opus).

cache-cliff does not judge difficulty itself: Claude does, by the rule. The plugin only keeps the result within your range. Live check: [evidence](evidence.md#clean-worker-model-range-2026-12-14).

## 6. clean-worker Bash

`worker_bash` is `false` by default: a PreToolUse hook on Bash (matcher `Bash`) denies every Bash call whose payload has `agent_type: cache-cliff:clean-worker` (`worker_bash_text`). The worker still has Read, Grep, Glob, Write, Edit, WebFetch and WebSearch. In one run on 2026-12-14 Grep and Glob were not in its tool list (cause not verified).

- **Why a hook and not the tools list:** agent frontmatter is static, so Bash stays in `agents/clean-worker.md` for `worker_bash: true` to work. Enforcement is the hook. Plugin hooks run inside subagents ([section 1](#1-what-a-subagent-starts-with-claude-code-any-surface-where-it-runs)). If the hook cannot run (no `python3`), the call is not blocked: this is fail-open.
- **With `worker_bash: true`:** commands that would send data out are still denied (`worker_net_text`). The command line is parsed with `shlex` and split on `|`, `;`, `&&` and `||`; no model judges it. Denied: curl with `-X`/`--request` other than GET/HEAD/OPTIONS, `-d`/`--data*`, `-F`/`--form*`, `-T`/`--upload-file` or `--json`; wget `--post-*`, `--body-*` or a non-GET `--method`; `gh api` with a non-GET method or `-f`/`-F`/`--field`/`--raw-field`/`--input`; other `gh` commands except `view`, `list`, `status`, `diff`, `checks`, `search` and `auth`; `git push` and `git send-email`; nc, ncat, netcat, socat, ssh, scp, sftp, telnet and ftp; rsync to `host:path`; `eval`; and `sh -c`/`bash -c` strings with any of these. A line that cannot be parsed is denied.
- This is a guard against mistakes, not a sandbox: a program that opens its own connections (python, node) is not detected.

## 7. clean-worker rules

`worker_rules_file` (empty by default) names a text file whose rules are added to the clean-worker's start context at SubagentStart, after the result-file instruction (`worker_rules_text`). A relative path is read under the project. The text is cut at `worker_rules_max_chars` (4000) with `worker_rules_cut_text`. A missing or unreadable file adds `worker_rules_missing_text` and does not stop the worker. Example: [examples/worker-rules.md](../examples/worker-rules.md).

## 8. clean-worker web access

WebFetch and WebSearch stay in the clean-worker's tools on purpose: research is one of the tasks it exists for, and without them it cannot read the web.

- **What they can do:** read only. WebFetch makes a GET request to a URL; WebSearch runs a search. Neither can send a body, so neither can write to a service.
- **Residual risk (not verified live):** some environments put credentials on outgoing requests for certain hosts, for example a cloud sandbox whose proxy authenticates traffic to connected services. There, a worker could READ such a host through WebFetch. It could not write to it: writes need Bash, which is off by default ([section 6](#6-clean-worker-bash)).
- **How to close it:** deny those hosts with a Claude Code permission rule such as `WebFetch(domain:example.com)` (`*.example.com` for subdomains), see [permissions](https://code.claude.com/docs/en/permissions); or remove WebFetch and WebSearch from `agents/clean-worker.md` in your copy.
