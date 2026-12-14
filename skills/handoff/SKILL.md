---
name: handoff
description: Write a handoff note for continuing this task in a fresh session (after /clear, or in a new thread), save it to a file and reply with only the path. Use when cache-cliff says a fresh session is cheaper, or when the user asks for a handoff.
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cache_cliff.py" handoff-prompt "${CLAUDE_SESSION_ID}"`

If the line above did not turn into instructions, write a handoff of at most 4,000 tokens with these sections: Goal; Done; Left, in order; Key files, commands and links; Decisions and constraints; Open questions. Save it to a new file `.claude/cache-cliff/work/handoff-<YYYY-MM-DD>-<HHMM>.md` (never overwrite: add -2, -3), copy it to `.claude/cache-cliff/work/handoff-latest.md`, and reply with only the file path and one line on what is left.
