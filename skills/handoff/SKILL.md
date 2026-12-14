---
name: handoff
description: Write a handoff note for continuing this task in a fresh session (after /clear, or in a new thread), save it to a file and reply with only the path. Use when cache-cliff says a fresh session is cheaper, or when the user asks for a handoff.
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cache_cliff.py" handoff-prompt "${CLAUDE_SESSION_ID}"`

If the line above did not turn into instructions, copy `templates/handoff.md` of the cache-cliff plugin to a new file `.claude/cache-cliff/work/handoff-<YYYY-MM-DD>-<HHMM>.md` (never overwrite: add -2, -3) and fill in every section (Goal, Done, Left, Key files, Commands, Decisions and constraints, Open questions, Next step) in at most `handoff_tokens` tokens (4,000 by default). Copy it to `.claude/cache-cliff/work/handoff-latest.md`, then reply with exactly two lines: the file path and the Next step line.
