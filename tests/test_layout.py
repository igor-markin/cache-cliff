import tempfile, os, subprocess, json, unittest
os.chdir(tempfile.mkdtemp())   # files the tests create never land in the repo

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Layout(unittest.TestCase):
    def test_single_plugin_manifest(self):
        # Claude Desktop rejects a repository with a nested .claude-plugin/plugin.json.
        found = []
        for d, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if x != '.git']
            if os.path.basename(d) == '.claude-plugin' and 'plugin.json' in files:
                found.append(os.path.relpath(os.path.join(d, 'plugin.json'), ROOT))
        self.assertEqual(found, [os.path.join('.claude-plugin', 'plugin.json')])

    def test_user_config_options_are_valid(self):
        # Claude Code refuses the whole plugin (no hooks run) when its manifest is invalid, e.g. an empty option:
        # "userConfig.worker_model_default.options.0: An option cannot be empty" (v0.2.7, 2026-12-14).
        with open(os.path.join(ROOT, '.claude-plugin', 'plugin.json')) as f: cfg = json.load(f)['userConfig']
        for k, v in cfg.items():
            opts = v.get('options')
            if opts is None: continue
            self.assertEqual(v.get('type'), 'string', k)
            for o in opts: self.assertTrue(isinstance(o, str) and o.strip(), f'{k}: option {o!r} is empty')
            self.assertEqual(len(opts), len(set(opts)), k)
            self.assertIn(v.get('default'), opts, k)

    def test_recorder_builds_outside_repo(self):
        out = subprocess.run(['python3', os.path.join(ROOT, 'scripts', 'dev', 'make_recorder.py')],
                             capture_output=True, text=True, check=True).stdout.strip()
        try:
            self.assertFalse(os.path.abspath(out).startswith(ROOT))
            with open(os.path.join(out, 'hooks', 'hooks.json')) as f: hooks = json.load(f)['hooks']
            self.assertEqual(sorted(hooks), ['PostToolUse', 'SessionStart', 'Stop', 'UserPromptSubmit'])
            self.assertTrue(os.path.exists(os.path.join(out, '.claude-plugin', 'plugin.json')))
        finally:
            subprocess.run(['rm', '-rf', out])


if __name__ == '__main__':
    unittest.main()


class Agents(unittest.TestCase):
    def test_clean_worker_frontmatter(self):
        t = open(os.path.join(ROOT, 'agents', 'clean-worker.md')).read()
        head = t.split('---')[1]
        fields = dict(l.split(':', 1) for l in head.strip().splitlines())
        self.assertEqual(fields['name'].strip(), 'clean-worker')
        self.assertTrue(fields['description'].strip())
        for banned in ('hooks', 'mcpServers', 'permissionMode'):   # ignored for plugin subagents
            self.assertNotIn(banned, fields)


class Skills(unittest.TestCase):
    def test_handoff_skill_calls_the_script(self):
        with open(os.path.join(ROOT, 'skills', 'handoff', 'SKILL.md')) as f: t = f.read()
        self.assertIn('name: handoff', t)
        self.assertIn('${CLAUDE_PLUGIN_ROOT}/scripts/cache_cliff.py" handoff-prompt "${CLAUDE_SESSION_ID}"', t)
        d = tempfile.mkdtemp()
        out = subprocess.run(['python3', os.path.join(ROOT, 'scripts', 'cache_cliff.py'), 'handoff-prompt', 'sid'],
                             capture_output=True, text=True, stdin=subprocess.DEVNULL,
                             env=dict(os.environ, HOME=d, CLAUDE_PROJECT_DIR=d)).stdout
        self.assertIn('handoff-latest.md', out)


class ReadmeSettings(unittest.TestCase):
    def test_every_setting_is_in_the_readme(self):
        import sys; sys.path.insert(0, os.path.join(ROOT, 'scripts')); import cache_cliff as cc
        with open(os.path.join(ROOT, 'README.md')) as f: r = f.read()
        sec = r[r.index('## Settings'):r.index('## FAQ')]
        self.assertEqual([k for k in cc.DEFAULTS if f'`{k}`' not in sec], [])
