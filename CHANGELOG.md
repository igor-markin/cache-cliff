# Changelog

All notable changes to this project are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

## [0.1.0] — 2026-12-14

### Added
- `UserPromptSubmit` hook that estimates whether continuing a long session costs more than a fresh one, using prompt-cache prices.
- Measures context size, fresh-session size, cache miss rate and cache TTL from your own session transcript; resets after `/compact`.
- Prices for Opus 5.5, Sonnet 5.5, Haiku 5.5 and Fable 5.2, with per-model overrides.
- Settings via `/config` (plugin options), `~/.claude/cache-cliff.json`, project `.claude/cache-cliff.json` or `CACHE_CLIFF_*` environment variables.
- Works in Claude Projects threads and other sessions without a transcript: estimates the context from characters counted on `PostToolUse`, `Stop` and the prompt, restarts the count on `SessionStart` (compact/clear), and suggests continuing in a new thread instead of `/compact`.
- `surface`, `show_to: auto` and `chars_per_token` settings.
- Plugin icon, marketplace manifest and one-command install.

[Unreleased]: https://github.com/igor-markin/cache-cliff/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/igor-markin/cache-cliff/releases/tag/v0.1.0
