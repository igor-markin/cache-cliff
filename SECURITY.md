# Security

cache-cliff reads only the local session transcript that Claude Code passes to the hook, writes one small state file
(`~/.claude/cache-cliff-state.json`) and, if you enable it, a log file. It makes no network calls and runs no
subprocesses. Any error makes the hook print nothing, so it can never block a prompt.

Please report a vulnerability through GitHub's private vulnerability reporting on this repository, not a public issue.
