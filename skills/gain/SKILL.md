---
name: gain
description: Show how much cache-cliff saved by trimming long output and what its own hints cost, as one net sum. Use when the user asks whether cache-cliff pays off or how much it saved. An optional argument limits the report to the last N days.
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cache_cliff.py" gain $ARGUMENTS`

Show the report above to the user as it is. Do not add your own estimates. If it says nothing is recorded yet, explain that rows appear after cache-cliff trims a long Bash output or adds a hint, and that the setting `ledger` turns recording on or off.
