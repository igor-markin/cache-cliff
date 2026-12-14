# Changelog

## 0.1.0 — 2026-12-14
- First release: UserPromptSubmit hook with a prompt-cache-aware break-even estimate.
- Measures context size, fresh-session size, cache miss rate and cache TTL from your own session transcript.
- Settings via `/config` (plugin options), `~/.claude/cache-cliff.json`, project `.claude/cache-cliff.json` or `CACHE_CLIFF_*` env.
