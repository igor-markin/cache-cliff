# Contributing

- Keep it dependency-free Python 3.9+ and safe: the hook must never block a prompt.
- Run `python3 -m unittest discover -s tests` before a pull request.
- Price changes: update `PRICES` in `scripts/cache_cliff.py` with a link to Anthropic's pricing page.
- Contributions are accepted under the Apache License 2.0 (inbound = outbound).

## Tests

- `python3 -m unittest discover -s tests` runs unit tests and end-to-end replays of `tests/fixtures/*.json` through the real hook commands. No network, no model calls; this is what CI runs.
- Add a fixture from a real session without sharing its text: build the dev recorder outside the repo for one run (`claude --plugin-dir "$(python3 scripts/dev/make_recorder.py)"` with `CACHE_CLIFF_RECORD=/tmp/rec.jsonl`), then `python3 scripts/dev/redact.py events /tmp/rec.jsonl tests/fixtures/NAME.json --name NAME` (and `redact.py transcript` for the session JSONL). Fill in `expect`. Review the diff before committing: only numbers, lengths and tool names should remain.
- Live test against the real CLI (costs tokens): `CACHE_CLIFF_LIVE=1 python3 -m unittest tests.live.test_live -v`.

## Issues

- Use the issue forms: **Bug report**, **Feature request** or **Price or model update**. Never paste transcripts or prompts.
- Questions go to [Discussions](https://github.com/igor-markin/cache-cliff/discussions).

## Releases

1. Move entries from **Unreleased** in `CHANGELOG.md` into a new `## [X.Y.Z] — YYYY-MM-DD` section and bump `version` in `.claude-plugin/plugin.json`.
2. Run `python3 scripts/dev/release_notes.py --check X.Y.Z`.
3. Tag and push: `git tag -a vX.Y.Z -m "cache-cliff X.Y.Z" && git push origin vX.Y.Z`.
4. The `release` workflow tests, checks the version, and publishes the GitHub release with notes and a zip.
