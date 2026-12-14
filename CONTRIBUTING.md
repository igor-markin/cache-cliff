# Contributing

- Keep it dependency-free Python 3.9+ and safe: the hook must never block a prompt.
- Run `python3 -m unittest discover -s tests` before a pull request.
- Price changes: update `PRICES` in `scripts/cache_cliff.py` with a link to Anthropic's pricing page.
- Contributions are accepted under the Apache License 2.0 (inbound = outbound).

## Issues

- Use the issue forms: **Bug report**, **Feature request** or **Price or model update**. Never paste transcripts or prompts.
- Questions go to [Discussions](https://github.com/igor-markin/cache-cliff/discussions).

## Releases

1. Move entries from **Unreleased** in `CHANGELOG.md` into a new `## [X.Y.Z] — YYYY-MM-DD` section and bump `version` in `.claude-plugin/plugin.json`.
2. Run `python3 scripts/dev/release_notes.py --check X.Y.Z`.
3. Tag and push: `git tag -a vX.Y.Z -m "cache-cliff X.Y.Z" && git push origin vX.Y.Z`.
4. The `release` workflow tests, checks the version, and publishes the GitHub release with notes and a zip.
