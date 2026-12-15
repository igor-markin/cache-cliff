# Security

cache-cliff makes no network calls and starts no subprocesses. It reads the session transcript that Claude Code passes
to its hooks (and, in that session's folder, the transcripts of its subagents) and writes only local files:

- per-session state in `~/.claude/cache-cliff/<session>.json` (setting `state_dir`);
- with `trim_big_output` (on by default), the full text of large Bash results in `~/.claude/cache-cliff/out/`
  (setting `output_dir`). **This can include secrets that a command printed.** The plugin never deletes these files:
  delete the folder when you like, or turn `trim_big_output` off;
- handoff files and clean-worker results in `<project>/.claude/cache-cliff/work/` (setting `work_dir`), plus a copy
  named `handoff-latest.md` (setting `handoff_latest`);
- with `ledger` (on by default), `<state_dir>/ledger.sqlite` (`~/.claude/cache-cliff/ledger.sqlite`): for each trim and
  each text cache-cliff gave the model, the time, session id, transcript path (it can show a project name), kind and
  character count. No command output and no prompt text. Delete the file or set `ledger: false`;
- if you set `log_file`, one line per run there.

It never blocks your prompt. It can stop things only in these documented ways: it sends Claude back to fix a handoff,
clean-worker result or reply that breaks its format; and it denies Bash inside `cache-cliff:clean-worker` unless
`worker_bash` is on, a clean-worker model outside your range and a clean-worker effort other than `worker_effort`. With
`worker_bash` on it still denies commands that send data out (`worker_net_text`).
If the hook itself fails, it prints nothing and lets everything through.

Please report a vulnerability through GitHub's private vulnerability reporting on this repository, not a public issue.
