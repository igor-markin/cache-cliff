---
name: settings
description: Show every cache-cliff setting with its current value, where that value comes from, and how to change it. Use when the user asks about cache-cliff settings or how to configure it.
---

!`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/cache_cliff.py" settings`

Show the table above to the user as it is. Then, in two or three lines, explain how to change a value: `/plugin`, then **Installed**, select cache-cliff and choose **Configure options** for the plugin options, a `cache-cliff.json` file in `~/.claude/` or the project's `.claude/` for any setting, or a `CACHE_CLIFF_<NAME>` environment variable. Point to https://github.com/igor-markin/cache-cliff#settings for what each setting means. Do not change any setting unless the user asks.
