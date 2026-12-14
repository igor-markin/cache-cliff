"""Golden tests: the exact output of every formatter with default settings (docs/formats.md), the runtime check,
and an audit that no output text is built outside the formatters."""
import ast, json, os, re, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))
os.chdir(tempfile.mkdtemp())
import cache_cliff as cc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S = dict(cc.DEFAULTS)
STATS = dict(c=286884, cw=400000, src='auto', win=1000000, turn=0.97, total=43.18, unpriced=0, runs=3,
             kinds=[('cache-cliff:clean-worker', 2), ('Explore', 1)], runs_usd=1.2, until='13:10', warm=True,
             stay=4.1, fresh=2.2)


class Golden(unittest.TestCase):
    def test_hint_measured(self):
        self.assertEqual(cc.fmt_hint(S, 'cli', False, 355000, 30000, 4000, 0.005, 60, 2, 'claude-opus-5-5', 0.85, 0.34, 400000, 'auto',
                                     runs_here=True),
            '🧗 cache-cliff: Each step re-reads 355,000 tokens (measured from this session, cache miss 0.5%, 88.8% of '
            '400,000 tokens; Claude Code compacts at or before that point (auto)). Cache warm, 58 of 60 min left. Your '
            'next 10 steps after this one (setting steps_ahead) cost $0.85 here vs $0.34 in a fresh session of 30,000 + '
            '4,000 handoff tokens, writing the handoff here included (Anthropic list prices, claude-opus-5-5). If the task is long: finish the current action, write a short handoff (done / left '
            '/ key files), then /clear and paste it — or /compact. The /cache-cliff:handoff command writes it for you. '
            'Short task left? Just finish here.')

    def test_hint_estimate_cold_project(self):
        self.assertEqual(cc.fmt_hint(S, 'project', True, 500000, 78071, 4000, 0.0142, 5, 10, 'claude-opus-5-5', 2.5, 1.1, 400000, 'auto', 4770, 1),
            '🧗 cache-cliff: The cache expired (10 min idle, TTL 5 min), so this turn re-writes it. Each step re-reads '
            '500,000 tokens (ESTIMATE, no transcript here: 1.168 × (78,071 start tokens + counted characters / 2.2 + 4,770 '
            'image tokens); measured error: median 7.5%, p90 21%; 1 attachment(s) of unknown size not included, 125.0% of '
            '400,000 tokens; Claude Code compacts at or before that point (auto)). Your next 10 steps (setting steps_ahead) cost $2.50 '
            'here vs $1.10 in a fresh session of 78,071 + 4,000 handoff tokens (Anthropic list prices, claude-opus-5-5). '
            'If the task is long: without asking, finish the current action, write the handoff with /cache-cliff:handoff, a'
            'sk the project\'s coordinator to start a new thread "<this title>, part N" with the handoff path and the person'
            "'s latest messages, tell the person in one line with a link to the new thread, then resolve this thread with a"
            ' line "Closed: handed off to <new thread>". PR subscriptions and pending questions move with it. Fewer steps l'
            'eft? Just finish here (setting project_handoff).')

    def test_nudge(self):
        self.assertEqual(cc.fmt_nudge(S, 'Bash', 32000),
            'cache-cliff: that Bash result was 32,000 characters and is now re-read on every step. Next time write long '
            'output to a file and read only what you need with the Grep tool (ripgrep) or rg; keep chat replies under '
            '3000 characters with a file link for the rest.')

    def test_trim_marker(self):
        self.assertEqual(cc.fmt_trim_marker(S, 47000, 50000, '/tmp/o/s-1.txt'),
            '[cache-cliff: 47,000 of 50,000 characters omitted. Full output: /tmp/o/s-1.txt. Read only the lines you '
            'need with the Grep tool (ripgrep) or rg.]')

    def test_stats_line_full(self):
        self.assertEqual(cc.fmt_stats(S, STATS),
            '🧗 286,884 tokens · compacts at 400,000 (auto), 72% used · window 1,000,000 · cache warm until 13:10 · '
            'this turn $0.97 · session $43.18 · subagents 3 (2 cache-cliff:clean-worker, 1 Explore) $1.20 · '
            'next 10: $4.10 here / $2.20 fresh')

    def test_stats_line_compaction_off_cold_unpriced(self):
        d = dict(STATS, src='auto-compact off', cw=1000000, warm=False, runs=0, stay=None, unpriced=2, turn=0.004)
        self.assertEqual(cc.fmt_stats(S, d),
            '🧗 286,884 tokens · window 1,000,000, 29% used (auto-compact off) · cache expired · this turn $0.0040 · '
            'session $43.18 (+2 without a list price)')

    def test_status_line(self):
        base = dict(c=286884, cw=400000, win=1000000)
        self.assertEqual(cc.fmt_status(S, dict(base, cache='warm, 58 of 60 min left', have=3, need=10, stay=None)),
            '🧗 286,884 / 400,000 until compaction (72%) · window 1,000,000 · cache warm, 58 of 60 min left · measuring (3/10 calls)')
        self.assertEqual(cc.fmt_status(S, dict(base, cache='expired', stay=0.85, fresh=0.34)),
            '🧗 286,884 / 400,000 until compaction (72%) · window 1,000,000 · cache expired · next 10: $0.85 here, $0.34 fresh')
        self.assertEqual(cc.fmt_status(S, None), '🧗 cache-cliff: waiting for the first model call')

    def test_log_line(self):
        body = cc.fmt_log('run', where='cli', kind='measured', c=355000, S=30000, miss=0.005, ttl=60, pause=2,
                          model='claude-opus-5-5', stay=0.85, fresh=0.34, unsized=0, hint=1)
        self.assertEqual(cc.fmt_log_line(body, now=1797240000),
            '2026-12-14T09:20:00Z cli measured C=355000 S=30000 miss=0.005 ttl=60 pause=2m model=claude-opus-5-5 '
            'stay=$0.8500 fresh=$0.3400 unsized=0 hint=1')
        self.assertEqual(cc.fmt_log('waiting', where='project', c=1, need=10, have=3),
                         'project measured C=1 waiting for 10 calls to measure miss (have 3)')

    def test_money(self):
        self.assertEqual((cc.fmt_money(0.0042), cc.fmt_money(0.01), cc.fmt_money(1234.5)), ('$0.0042', '$0.01', '$1,234.50'))

    def test_diet_rule_and_block_text(self):
        self.assertEqual(cc.diet_rule(S),
            'Keep this session cheap: every token in the context is re-read on every step. When an answer or a command '
            'output would be longer than 3000 characters, write it to a file and put only a short summary and the file '
            'path in the chat. For long command output, redirect it to a file and read only the lines you need with the '
            'Grep tool (ripgrep) or rg. Read a document in full only when its exact content matters. For a self-contained '
            'task with a long result, you can delegate it to the cache-cliff:clean-worker agent: give it the whole task '
            'and the work folder .claude/cache-cliff/work; it returns only a file path and a short summary. Choose its '
            'model by difficulty with the Agent tool\'s model parameter: haiku to find, extract, reformat or count; '
            'sonnet for research, reviews, analysis and ordinary code; opus for architecture, hard reasoning and disputed decisions. '
            'cache-cliff keeps the choice between haiku and opus and uses sonnet when you name none.')
        self.assertEqual(cc.text(S, 'strict_text'),
            ' Your message was not sent (setting on_hint=strict). Send it again to continue in this session.')

    def test_settings_report_header_and_rows(self):
        r = cc.fmt_settings_report({'HOME': tempfile.mkdtemp(), 'CLAUDE_PROJECT_DIR': tempfile.mkdtemp()})
        lines = r.split('\n')
        self.assertEqual(lines[2:4], ['| Setting | Value | Source |', '|---|---|---|'])
        self.assertEqual(lines[4], '| `steps_ahead` | `10` | default |')
        self.assertEqual(len([x for x in lines if x.startswith('| `')]), len(cc.DEFAULTS))

    def test_state_file_is_json_object(self):
        d = tempfile.mkdtemp()
        old, cc.STATE_DIR = cc.STATE_DIR, d
        try:
            cc.save_state('s/1', {'last': 1.5, 'chars': 10})
            with open(os.path.join(d, 's1.json')) as f: self.assertEqual(json.load(f), {'last': 1.5, 'chars': 10})
        finally: cc.STATE_DIR = old


class RuntimeCheck(unittest.TestCase):
    def test_malformed_output_is_never_emitted(self):
        self.assertEqual(cc.checked(S, 'stats line', 'a {x}', 'stats_texts'),
            'cache-cliff: the stats line was not shown because it is malformed: it has the unfilled field {x}. Check the setting stats_texts.')
        self.assertEqual(cc.checked(S, 'nudge', 'a\nb', 'nudge_text', True),
            'cache-cliff: the nudge was not shown because it is malformed: it must be one line. Check the setting nudge_text.')
        self.assertEqual(cc.checked(S, 'hint', '', 'hint_text'),
            'cache-cliff: the hint was not shown because it is malformed: it is empty. Check the setting hint_text.')

    def test_own_text_that_breaks_the_format_is_caught(self):
        s = dict(S, stats_texts={'turn': 'turn {{usd}}'}, nudge_text='line one\nline two {chars}')
        self.assertIn('unfilled field {usd}', cc.fmt_stats(s, STATS))
        self.assertIn('must be one line', cc.fmt_nudge(s, 'Bash', 1))


# Functions allowed to build text with f-strings, and why. Everything else must call a formatter.
ALLOWED = {
    'formatter': {'hook_output_problems', 'fmt_hint', 'fmt_nudge', 'fmt_trim_marker', 'fmt_stats', 'fmt_status', 'fmt_money', 'fmt_settings_report', 'checked'},
    'validator message': {'validate_doc', 'check_reply', 'check_handoff_reply', 'net_write', 'config_problems', 'load_settings_sources'},
    'file name or path': {'handoff_path', 'worker_path', 'template_path', 'doc_kind', 'handoff_prompt', 'trim_output'},
}


class Audit(unittest.TestCase):
    def test_no_text_built_outside_formatters(self):
        with open(os.path.join(ROOT, 'scripts', 'cache_cliff.py')) as f: tree = ast.parse(f.read())
        allowed = set().union(*ALLOWED.values())
        found = set()
        for fn in ast.walk(tree):
            if isinstance(fn, ast.FunctionDef) and fn.name not in allowed:
                inner = {id(n) for g in ast.walk(fn) if isinstance(g, ast.FunctionDef) and g is not fn for n in ast.walk(g)}
                if any(isinstance(n, (ast.JoinedStr,)) for n in ast.walk(fn) if id(n) not in inner): found.add(fn.name)
        self.assertEqual(found, set(), 'f-strings outside formatters')

    def test_emitted_strings_come_from_settings(self):
        """Every print() in main() prints JSON or a formatter result, never a literal text."""
        with open(os.path.join(ROOT, 'scripts', 'cache_cliff.py')) as f: tree = ast.parse(f.read())
        main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        for n in ast.walk(main):
            if isinstance(n, ast.Call) and getattr(n.func, 'id', '') == 'print':
                arg = n.args[0]
                self.assertFalse(isinstance(arg, (ast.Constant, ast.JoinedStr)), ast.dump(arg)[:80])

    def test_every_text_setting_is_used(self):
        with open(os.path.join(ROOT, 'scripts', 'cache_cliff.py')) as f: src = f.read()
        for k in [k for k, v in cc.DEFAULTS.items() if k.endswith(('_text', '_marker', '_prompt', '_rule', '_note'))]:
            self.assertRegex(src, r"'%s'\)|'%s'," % (k, k), k)


class HookOutput(unittest.TestCase):
    def test_documented_shapes_pass(self):
        ok = [('SessionStart', {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': 'x'}, 'systemMessage': 'y'}),
              ('UserPromptSubmit', {'decision': 'block', 'reason': 'r'}),
              ('PostToolUse', {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': {'stdout': 'a', 'stderr': ''}}}),
              ('SubagentStop', {'decision': 'block', 'reason': 'r'}),
              ('Stop', {'systemMessage': 'line'})]
        for ev, out in ok: self.assertIsNone(cc.hook_output_problems(ev, out), ev)

    def test_malformed_shapes_are_refused(self):
        bad = [('Stop', {}, 'non-empty JSON object'),
               ('Stop', {'systemMessage': ''}, 'systemMessage must be non-empty'),
               ('SessionStart', {'decision': 'block', 'reason': 'r'}, 'decision is not allowed for SessionStart'),
               ('UserPromptSubmit', {'decision': 'block'}, 'with a reason'),
               ('PostToolUse', {'hookSpecificOutput': {'hookEventName': 'Stop', 'additionalContext': 'x'}}, 'must be PostToolUse'),
               ('UserPromptSubmit', {'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit', 'updatedToolOutput': {}}}, 'not allowed for UserPromptSubmit'),
               ('PostToolUse', {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'updatedToolOutput': {'stdout': 1}}}, 'Bash shape'),
               ('Stop', {'foo': 1}, 'unknown top-level fields foo')]
        for ev, out, why in bad: self.assertIn(why, cc.hook_output_problems(ev, out), (ev, out))

    def test_emit_prints_an_error_instead_of_a_malformed_output(self):
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf): cc.emit('Stop', {'systemMessage': ''})
        self.assertEqual(json.loads(buf.getvalue()), {'systemMessage':
            'cache-cliff: the Stop output was not shown because it is malformed: systemMessage must be non-empty text. Check the setting (code).'})

    def test_command_modes_print_valid_text(self):
        import subprocess
        d = tempfile.mkdtemp()
        env = dict(os.environ, HOME=d, CLAUDE_PROJECT_DIR=d)
        for mode in ('settings', 'handoff-prompt'):
            out = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'cache_cliff.py'), mode], env=env,
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
            self.assertFalse(out.startswith('cache-cliff: the '), out[:200])
            self.assertTrue(out.strip(), mode)
        out = subprocess.run([sys.executable, os.path.join(ROOT, 'scripts', 'cache_cliff.py'), 'schema'], env=env,
                             capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
        self.assertEqual(json.loads(out), json.loads(json.dumps(cc.config_schema())))
