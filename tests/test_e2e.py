"""End-to-end: run the hook commands exactly as hooks/hooks.json declares them, in a throwaway HOME,
and replay whole sessions from tests/fixtures/*.json (real Claude Code sessions, redacted).

Fixture format: {"env": {...}, "transcript": "file.jsonl" | null, "events": [{"event", "payload"}],
                 "expect": {"hints": n, "nudges": n, "rules": n, "contains": [...], "not_contains": [...]}}
A string redacted as {"__chars__": n} is expanded back to n characters of text, {"__binary__": n} to base64.
"""
import glob, json, os, shlex, subprocess, sys, tempfile, time, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
FIXTURES = os.path.join(ROOT, 'tests', 'fixtures')
HOOKS = json.load(open(os.path.join(ROOT, 'hooks', 'hooks.json')))['hooks']
CLEAN_ENV = {k: v for k, v in os.environ.items()
             if not k.startswith(('CACHE_CLIFF_', 'CLAUDE_PLUGIN_OPTION_', 'CLAUDE_CODE_'))}


def command(event):
    cmd = HOOKS[event][0]['hooks'][0]['command']
    return cmd.replace('${CLAUDE_PLUGIN_ROOT}', ROOT)


def expand(v):
    if isinstance(v, dict):
        if set(v) == {'__chars__'}: return ('redacted text line\n' * (v['__chars__'] // 19 + 1))[:v['__chars__']]
        if set(v) == {'__binary__'}: return 'iVBORw0KGgo' + 'A' * v['__binary__']
        if set(v) == {'__png__'}:
            import base64, struct
            w, h = v['__png__']
            head = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
            return base64.b64encode(head + b'\0' * 300_000).decode()
        return {k: expand(x) for k, x in v.items()}
    if isinstance(v, list): return [expand(x) for x in v]
    return v


def run(event, payload, home, env=None):
    e = dict(CLEAN_ENV, HOME=home, **(env or {}))
    t = time.time()
    p = subprocess.run(command(event), shell=True, input=json.dumps(payload), capture_output=True,
                       text=True, env=e, timeout=15)
    return p, time.time() - t


class HookContract(unittest.TestCase):
    """Every declared hook exits 0, prints nothing or one valid JSON object for its own event, fast."""

    def test_all_hooks_tolerate_garbage(self):
        with tempfile.TemporaryDirectory() as home:
            for event in HOOKS:
                for stdin in ('', 'not json', '{}', '[]', '{"session_id": 5, "tool_response": null}'):
                    p = subprocess.run(command(event), shell=True, input=stdin, capture_output=True, text=True,
                                       env=dict(CLEAN_ENV, HOME=home), timeout=15)
                    self.assertEqual(p.returncode, 0, (event, stdin, p.stderr))
                    self.assertEqual(p.stderr, '', (event, stdin))

    def test_declared_events_and_speed(self):
        self.assertEqual(set(HOOKS), {'UserPromptSubmit', 'PostToolUse', 'Stop', 'SessionStart'})
        with tempfile.TemporaryDirectory() as home:
            for event in HOOKS:
                p, dt = run(event, {'session_id': 'speed', 'hook_event_name': event, 'source': 'startup',
                                    'tool_name': 'Bash', 'tool_input': {}, 'tool_response': 'ok', 'prompt': 'hi'}, home)
                self.assertEqual(p.returncode, 0)
                self.assertLess(dt, 2.0, event)
                if p.stdout.strip():
                    out = json.loads(p.stdout)
                    self.assertEqual(out['hookSpecificOutput']['hookEventName'], event)


class Sessions(unittest.TestCase):
    """Replays every fixture session through the real hook commands."""

    def replay(self, path):
        with open(path) as f: fx = json.load(f)
        outs = []
        with tempfile.TemporaryDirectory() as home:
            tpath = ''
            if fx.get('transcript'):
                tpath = os.path.join(FIXTURES, fx['transcript'])
            for step in fx['events']:
                payload = expand(step['payload'])
                if payload.get('transcript_path') == '{TRANSCRIPT}': payload['transcript_path'] = tpath
                p, _ = run(step['event'], payload, home, fx.get('env'))
                self.assertEqual(p.returncode, 0, p.stderr)
                if p.stdout.strip():
                    out = json.loads(p.stdout)
                    self.assertEqual(out.get('hookSpecificOutput', {}).get('hookEventName', step['event']), step['event'])
                    outs.append((step['event'], out))
        return fx, outs

    def test_fixtures(self):
        files = sorted(glob.glob(os.path.join(FIXTURES, '*.json')))
        self.assertTrue(files, 'no fixtures')
        for path in files:
            with self.subTest(fixture=os.path.basename(path)):
                fx, outs = self.replay(path)
                exp = fx['expect']
                text = ' '.join(json.dumps(o, ensure_ascii=False) for _, o in outs)
                count = lambda ev: sum(1 for e, _ in outs if e == ev)
                for key, ev in (('hints', 'UserPromptSubmit'), ('nudges', 'PostToolUse'), ('rules', 'SessionStart')):
                    if exp.get(key) is not None: self.assertEqual(count(ev), exp[key], key)
                for s in exp.get('contains', []): self.assertIn(s, text)
                for s in exp.get('not_contains', []): self.assertNotIn(s, text)


if __name__ == '__main__':
    unittest.main()
