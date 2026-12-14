"""Live test against the real Claude Code CLI. Costs real tokens (~$0.2-0.5 a run), so it is opt-in:

    CACHE_CLIFF_LIVE=1 python3 -m unittest tests.live.test_live -v

Needs `claude` on PATH and a signed-in account. If cache-cliff is also installed as a plugin, disable it
for the run (`claude plugin disable cache-cliff@cache-cliff`) so only this checkout's hooks fire.
Checks, in two real turns of one session:
  1. SessionStart fires (state file appears) and a big Bash output gets the output-diet nudge;
  2. on the resumed turn, the break-even hint fires from the real transcript (measured, not estimated).
"""
import json, os, shutil, subprocess, tempfile, unittest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
STATE = os.path.join(os.path.expanduser('~'), '.claude', 'cache-cliff')
MODEL = os.environ.get('CACHE_CLIFF_LIVE_MODEL', 'claude-haiku-5-5')


@unittest.skipUnless(os.environ.get('CACHE_CLIFF_LIVE') == '1' and shutil.which('claude'), 'live test is opt-in')
class Live(unittest.TestCase):
    def claude(self, prompt, env, resume=None):
        cmd = ['claude', '-p', prompt, '--plugin-dir', ROOT, '--model', MODEL, '--output-format', 'json',
               '--allowedTools', 'Bash(seq:*)']
        if resume: cmd += ['--resume', resume]
        p = subprocess.run(cmd, capture_output=True, text=True, env=dict(os.environ, **env), timeout=300, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        return json.loads(p.stdout)

    def test_two_turns(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = os.path.join(tmp, 'cc.log')
            env = {'CACHE_CLIFF_LOG_FILE': log, 'CACHE_CLIFF_BIG_TOOL_OUTPUT_CHARS': '1000',
                   'CACHE_CLIFF_TRIM_BIG_OUTPUT': '0'}   # a trimmed result never nudges (cache_cliff.py, mode tool)
            # The output-diet rule makes Claude redirect long output to a file (seen live 14.12), so ask for no redirect.
            r1 = self.claude('Run exactly `seq 1 3000` with the Bash tool, no redirect, no pipe. '
                             'Then reply with the single word: done', env)
            sid = r1['session_id']
            path = os.path.join(STATE, sid + '.json')
            try:
                with open(path) as f: st = json.load(f)
                self.assertGreater(st.get('chars', 0), 1000, st)
                self.assertIn('nudged_at_chars', st, 'output-diet nudge did not fire')

                env2 = dict(env, CACHE_CLIFF_FRESH_START_TOKENS='1', CACHE_CLIFF_HANDOFF_TOKENS='0',
                            CACHE_CLIFF_MIN_CONTEXT_TOKENS='1', CACHE_CLIFF_SURFACE='cli',
                            CACHE_CLIFF_MISS_RATE_MIN_CALLS='1')   # a two-turn session has few calls
                self.claude('Reply with the single word: ok', env2, resume=sid)
                with open(log) as f: lines = f.read().splitlines()
                self.assertTrue(any('measured' in l and 'hint=1' in l for l in lines), lines[-5:])
            finally:
                if os.path.exists(path): os.remove(path)


if __name__ == '__main__':
    unittest.main()
