# Contributing

- Keep it dependency-free Python 3.9+ and safe: the hook must never block a prompt.
- Run `python3 -m unittest discover -s tests` before a pull request.
- Price changes: update `PRICES` in `scripts/cache_cliff.py` with a link to Anthropic's pricing page.
- Contributions are accepted under the Apache License 2.0 (inbound = outbound).
