---
cache_cliff_handoff: 1
created: 2026-12-14T12:05:00+02:00
session: 9bcc7a21-56d6-49a1-8e52-2c7016a580ad
project_dir: /Users/me/cache-cliff
model: claude-opus-5-5
context_tokens: 286884
---

# Goal

Make every cache-cliff output a documented, tested setting with a strict format.

# Done

Texts, sizes and the stats line are settings (scripts/cache_cliff.py, DEFAULTS).
Handoff files get unique names and are never overwritten.

# Left

1. Add the JSON schema for cache-cliff.json and check it on load.
2. Write docs/formats.md with an example per format.
3. Open the pull request and wait for CI.

# Key files

scripts/cache_cliff.py — the hook script; all formatters and validators
templates/handoff.md — the handoff template this file follows
docs/how-it-works.md — every formula and its source

# Commands

```bash
python3 -m unittest discover -s tests
claude plugin validate --strict .
```

# Decisions and constraints

Strict mode stays off by default (on_hint: remind).
No merge and no tag without the owner's yes.

# Open questions

none

# Next step

Add schemas/cache-cliff.schema.json and validate settings files against it in load_settings_sources.
