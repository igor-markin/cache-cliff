"""Offline tests. Run: python3 -m unittest discover -s tests"""
import math
import json, os, re, sys, tempfile, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
# Run the same inside a Claude Code session (cloud, Projects) as in CI: the plugin reads
# CLAUDE_CODE_ENTRYPOINT, CLAUDE_CODE_AUTO_COMPACT_WINDOW, CLAUDE_AUTOCOMPACT_PCT_OVERRIDE and its own options from the environment.
for _k in [k for k in os.environ if k.startswith(('CACHE_CLIFF_', 'CLAUDE_PLUGIN_OPTION_', 'CLAUDE_CODE_', 'CLAUDE_AUTOCOMPACT'))]:
    del os.environ[_k]
import cache_cliff as cc
os.chdir(tempfile.mkdtemp())   # files the tests create never land in the repo


def iso(t): return time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime(t))


def transcript(calls, compact_at=None):
    """calls: [(epoch, context_tokens, write_tokens)] -> path of a Claude Code-shaped JSONL."""
    fd, path = tempfile.mkstemp(suffix='.jsonl')
    with os.fdopen(fd, 'w') as f:
        for i, (at, c, w) in enumerate(calls):
            if compact_at is not None and i == compact_at:
                f.write(json.dumps({'type': 'system', 'subtype': 'compact_boundary', 'timestamp': iso(at - 1)}) + '\n')
            u = {'input_tokens': 2, 'cache_read_input_tokens': c - w - 2, 'cache_creation_input_tokens': w,
                 'cache_creation': {'ephemeral_1h_input_tokens': w, 'ephemeral_5m_input_tokens': 0}}
            f.write(json.dumps({'type': 'assistant', 'timestamp': iso(at),
                                'message': {'id': f'm{i}', 'model': 'claude-opus-5-5', 'usage': u}}) + '\n')
    return path


S = dict(cc.DEFAULTS)
CLEAN = {'HOME': tempfile.mkdtemp(), 'CLAUDE_PROJECT_DIR': tempfile.mkdtemp()}   # no real settings files


class Cast(unittest.TestCase):
    def test_numbers_keep_their_fraction(self):
        # an int default (local_per_usd: 0) must not cut "3.32" to 3
        self.assertEqual(cc._cast(0, '3.32'), 3.32)
        self.assertEqual(cc._cast(0, '0.005'), 0.005)
        self.assertEqual(cc._cast(0.0, '2'), 2.0)

    def test_whole_numbers_stay_int(self):
        self.assertEqual(cc._cast(10, '12'), 12)
        self.assertIsInstance(cc._cast(10, '12'), int)
        self.assertIsInstance(cc._cast(10, '12.0'), int)


class Formula(unittest.TestCase):
    P = cc.PRICES['claude-opus-5-5'][0][1]

    def test_small_context_stays(self):
        stay, fresh = cc.costs(80_000, 30_000, 4000, 10, 0.021, 60, 1, self.P)
        self.assertLess(stay, fresh)

    def test_big_context_moves(self):
        stay, fresh = cc.costs(400_000, 30_000, 4000, 10, 0.021, 60, 1, self.P)
        self.assertGreater(stay, fresh)

    def test_cold_cache_alone_does_not_favour_fresh(self):
        # strict: the handoff is written in this session, so an expired cache is re-written on both sides
        warm = cc.costs(80_000, 30_000, 4000, 10, 0.021, 60, 1, self.P, out=25.0)
        cold = cc.costs(80_000, 30_000, 4000, 10, 0.021, 60, 90, self.P, out=25.0)
        self.assertGreater(cold[0], warm[0])
        self.assertAlmostEqual(cold[0] - warm[0], cold[1] - warm[1])

    @staticmethod
    def side(c, n, d, cold, w=2.0, r=0.05, inp=4.0):
        return (sum((c + k * d) * r + d * w for k in range(n)) + ((c + d) * w - c * r - d * w if cold else 0)) * inp / 1e6

    def test_strict_fresh_pays_the_handoff_turn(self):
        # writes per step are absolute: D = miss * C new tokens on both sides; the handoff turn reads C (re-writes
        # it, cold) and outputs H tokens before the fresh session starts
        c, S_, H, miss = 400_000, 30_000, 4000, 0.01
        d = miss * c
        for pause, cold in ((1, False), (90, True)):
            stay, fresh = cc.costs(c, S_, H, 10, miss, 60, pause, self.P, out=25.0)
            self.assertAlmostEqual(stay, self.side(c, 10, d, cold))
            hand = (c * (8.0 if cold else 0.2) + H * 25.0) / 1e6
            self.assertAlmostEqual(fresh, hand + self.side(S_ + H, 10, d, True))

    def test_remind_leaves_out_this_turn_and_adds_the_handoff_turn(self):
        # this turn runs here either way, so its cold re-write is on neither side; fresh pays one more warm turn here
        # (c re-read + H output) and then (S + H) as before; both count the 10 steps after this one
        c, S_, H, miss = 271_593, 89_458, 4000, 0.0285
        d = miss * c
        stay, fresh = cc.costs(c, S_, H, 10, miss, 60, 10**6, self.P, handoff_out=20.0)
        self.assertAlmostEqual(stay, self.side(c, 10, d, False))
        self.assertAlmostEqual(fresh, (c * 0.2 + H * 20) / 1e6 + self.side(S_ + H, 10, d, True))

    def test_context_grows_on_both_sides(self):
        one = cc.costs(300_000, 30_000, 4000, 1, 0.02, 60, 1, self.P, out=25.0)
        ten = cc.costs(300_000, 30_000, 4000, 10, 0.02, 60, 1, self.P, out=25.0)
        self.assertGreater(ten[0] - one[0], 9 * cc._side(300_000, 1, 0, 60, False, self.P))

    def test_more_misses_cost_more(self):
        self.assertLess(cc.costs(200_000, 30_000, 0, 10, 0.0, 60, 1, self.P)[0],
                        cc.costs(200_000, 30_000, 0, 10, 0.1, 60, 1, self.P)[0])


class Hook(unittest.TestCase):
    def test_measures_from_transcript(self):
        now = time.time()
        calls = [(now - 600 + i, 30_000 + i * 20_000, 1000) for i in range(15)]
        path = transcript(calls)
        msg, line = cc.decide({'transcript_path': path, 'session_id': 'a'}, S, now=now, state={})
        self.assertIn('C=310000', line)
        self.assertIn('S=30000', line)
        self.assertIn('ttl=60', line)
        self.assertIsNotNone(msg)

    def test_hint_once_then_after_growth(self):
        now = time.time()
        st = {}
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        self.assertIsNotNone(cc.decide({'transcript_path': path, 'session_id': 'b'}, S, now=now, state=st)[0])
        self.assertIsNone(cc.decide({'transcript_path': path, 'session_id': 'b'}, S, now=now, state=st)[0])
        path2 = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(17)])
        self.assertIsNotNone(cc.decide({'transcript_path': path2, 'session_id': 'b'}, S, now=now, state=st)[0])

    def test_compaction_resets(self):
        now = time.time()
        calls = [(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)] + [(now - 10, 40_000, 1000)]
        path = transcript(calls, compact_at=14)
        msg, line = cc.decide({'transcript_path': path, 'session_id': 'c'}, S, now=now, state={})
        self.assertIsNone(msg)
        self.assertIn('C=40000', line)

    def test_quiet_without_transcript(self):
        self.assertIsNone(cc.decide({'transcript_path': '/nope.jsonl'}, S, state={})[0])


class Projects(unittest.TestCase):
    ENV = {'CLAUDE_CODE_ENTRYPOINT': 'remote_projects'}
    EST = dict(S, chars_per_token=3.0, fresh_start_tokens=60_000, estimate_calibration=1.0)

    def test_detects_projects(self):
        self.assertEqual(cc.surface(S, self.ENV), 'project')
        self.assertEqual(cc.surface(S, {}), 'cli')
        self.assertEqual(cc.surface(dict(S, surface='project'), {}), 'project')

    def test_estimate_on_by_default_with_measured_calibration(self):
        now = time.time()
        st = {'chars': 1_500_000, 'prev_last': now - 60}
        msg, line = cc.decide({'transcript_path': '', 'session_id': 'p0'}, S, now=now, state=st, env=self.ENV)
        self.assertIn(f'C={int(1.168 * (78071 + 1_500_000 / 2.2))}', line)
        self.assertIn('miss=0.014', line)
        self.assertIn('ESTIMATE', msg)
        self.assertIn('measured error: median 7.5%, p90 21%', msg)

    def test_min_saving_pct(self):
        now = time.time()
        ev = {'transcript_path': '', 'session_id': 'p9'}
        self.assertIsNotNone(cc.decide(ev, dict(S, min_saving_pct=0), now=now, state={'chars': 900_000, 'prev_last': now - 60}, env=self.ENV)[0])
        self.assertIsNone(cc.decide(ev, dict(S, min_saving_pct=95), now=now, state={'chars': 900_000, 'prev_last': now - 60}, env=self.ENV)[0])

    def test_estimate_can_be_off(self):
        st = {'chars': 900_000}
        line = cc.decide({'session_id': 'p1'}, dict(S, estimate_without_transcript=False), state=st, env=self.ENV)[1]
        self.assertIn('estimate off', line)

    def test_estimate_is_labelled_and_says_new_thread(self):
        now = time.time()
        st = {'chars': 1_800_000, 'image_tokens': 4770, 'unsized': 1, 'prev_last': now - 60}
        msg, line = cc.decide({'transcript_path': '', 'session_id': 'p'}, self.EST, now=now, state=st, env=self.ENV)
        self.assertIn('project est', line)
        self.assertIn('C=664770', line)            # 60,000 + 1,800,000 / 3 + 4,770
        self.assertIn('new thread', msg)
        self.assertNotIn('/compact', msg)
        self.assertIn('ESTIMATE', msg)
        self.assertIn('1 attachment(s) of unknown size not included', msg)
        self.assertNotIn('~', msg)

    def test_quiet_when_small(self):
        st = {'chars': 30_000}
        self.assertIsNone(cc.decide({'session_id': 'q'}, self.EST, state=st, env=self.ENV)[0])

    def test_cli_message_keeps_compact_and_exact_numbers(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        msg = cc.decide({'transcript_path': path, 'session_id': 'r'}, S, now=now, state={}, env={})[0]
        self.assertIn('/compact', msg)
        self.assertIn('355,000 tokens', msg)
        self.assertIn('measured from this session', msg)
        self.assertNotIn('~', msg)


class OutputDiet(unittest.TestCase):
    def test_rule_uses_settings(self):
        r = cc.diet_rule(dict(S, long_output_chars=1500, search_tool='fastgrep'))
        self.assertIn('1500 characters', r)
        self.assertIn('fastgrep', r)

    def test_custom_rule(self):
        self.assertEqual(cc.diet_rule(dict(S, diet_rule='Files over {long}.', worker_note='')), 'Files over 3000.')
        self.assertEqual(cc.diet_rule(dict(S, diet_rule='Files.', worker_note=' Agent {work}.', worker_model_rule='')), 'Files. Agent .claude/cache-cliff/work.')

    def test_nudge_big_output_once_then_rate_limited(self):
        st = {'chars': 50_000}
        ev = {'tool_name': 'Bash'}
        self.assertIsNone(cc.diet_nudge(ev, st, S, 5_000))
        self.assertIn('50,000 characters', cc.diet_nudge(ev, st, S, 50_000))
        st['chars'] += 50_000
        self.assertIsNone(cc.diet_nudge(ev, st, S, 50_000))
        st['chars'] += 60_000
        self.assertIsNotNone(cc.diet_nudge(ev, st, S, 50_000))

    def test_nudge_off_and_ignored(self):
        self.assertIsNone(cc.diet_nudge({'tool_name': 'Bash'}, {}, dict(S, output_diet=False), 99_999))
        self.assertIsNone(cc.diet_nudge({'tool_name': 'Read'}, {}, dict(S, diet_ignore_tools=['Read']), 99_999))

    def test_bool_and_list_env(self):
        s = cc.load_settings({'CACHE_CLIFF_OUTPUT_DIET': 'false', 'CACHE_CLIFF_DIET_IGNORE_TOOLS': 'Read, Glob',
                              'CLAUDE_PROJECT_DIR': '/nonexistent'})
        self.assertFalse(s['output_diet'])
        self.assertEqual(s['diet_ignore_tools'], ['Read', 'Glob'])


class Sizes(unittest.TestCase):
    """Image numbers are Anthropic's: https://platform.claude.com/docs/en/build-with-claude/vision
    and the reference resized_size() in .../vision-coordinates."""
    B64 = 'iVBORw0KGgo' + 'A' * 444_000      # a PNG signature with an unreadable header

    @staticmethod
    def png(w, h):
        import base64, struct
        head = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
        return base64.b64encode(head + b'\0' * 6000).decode()

    def test_doc_table_high_resolution_tier(self):
        for (w, h), tokens in {(200, 200): 64, (1000, 1000): 1296, (1092, 1092): 1521, (1920, 1080): 2691,
                               (2000, 1500): 3888, (3840, 2160): 4784}.items():
            self.assertEqual(cc.image_tokens(self.png(w, h)), tokens, (w, h))
        self.assertEqual(cc.resized_size(3840, 2160), (2576, 1449))

    def test_doc_table_standard_tier(self):
        std = dict(S, image_max_edge=1568, image_max_visual_tokens=1568)
        self.assertEqual(cc.resized_size(1920, 1080, std), (1456, 819))
        self.assertEqual(cc.resized_size(1075, 1520, std), (924, 1307))       # the doc's A4 example
        self.assertEqual(cc.image_tokens(self.png(1920, 1080), std), 1560)
        self.assertEqual(cc.image_tokens(self.png(2000, 1500), std), 1564)

    def test_measured_session_sizes(self):
        # 14.12, clean run (no MCP, no hooks): 1024x1024 PNG = 1,368 tokens more than 28x28 (rule: 37*37 - 1).
        # A 2940x1714 screenshot arrived as 2520x1469, matching the reference resize.
        self.assertEqual(cc.resized_size(2940, 1714), (2520, 1469))
        self.assertEqual(cc.image_tokens(self.png(2520, 1469)), 4770)
        self.assertEqual(cc.image_tokens(self.png(1024, 1024)), 1369)

    def test_patch_is_a_setting(self):
        self.assertEqual(cc.visual_tokens(56, 56, dict(S, image_patch_px=14)), 16)

    def test_images_never_count_as_text(self):
        m = cc.measure_size([{'type': 'text', 'text': 'hi'}, {'type': 'image', 'source': {'data': self.png(200, 200)}}])
        self.assertEqual(m, (len('type') + len('text') + len('text') + 2, 64, 0))
        self.assertEqual(cc.size({'type': 'image', 'source': {'data': self.B64}}), 0)

    def test_unknown_attachments_are_counted_apart(self):
        self.assertEqual(cc.measure_size(self.B64)[1:], (0, 1))              # unreadable PNG header
        self.assertEqual(cc.measure_size('JVBERi0xLjcK' + 'A' * 5000), (0, 0, 1))   # PDF

    def test_detection_by_signature_only(self):
        self.assertIsNone(cc.attachment_kind('A' * 10_000))                 # long base64-like text is text
        self.assertEqual(cc.attachment_kind('/9j/4AAQSkZJRgABAQ'), 'jpeg')
        text = 'line of log output\n' * 5000
        self.assertEqual(cc.size(text), len(text))

    def test_screenshot_read_does_not_nudge(self):
        ev = {'tool_name': 'Read'}
        self.assertIsNone(cc.diet_nudge(ev, {'chars': 0}, S, cc.size({'type': 'image', 'file': {'base64': self.B64}})))


class FormulaSettings(unittest.TestCase):
    def test_haiku_prompt_tiers(self):
        self.assertEqual(cc.rates('claude-haiku-5-5', S, 100_000), (0.10, 0.125, 0.20, 0.01))
        self.assertEqual(cc.rates('claude-haiku-5-5', S, 100_001), (0.50, 0.625, 1.00, 0.05))
        self.assertEqual(cc.rates('x', dict(S, prices={'x': [1, 2, 3, 4]})), (1, 2, 3, 4))
        self.assertEqual(cc.rates('x', dict(S, prices={'x': [[10, [1, 2, 3, 4]], [None, [5, 6, 7, 8]]]}), 11), (5, 6, 7, 8))

    def test_tiers_price_each_side(self):
        hi, lo = cc.rates('claude-haiku-5-5', S, 300_000), cc.rates('claude-haiku-5-5', S, 34_000)
        stay, fresh = cc.costs(300_000, 30_000, 4000, 10, 0.02, 5, 1, hi, lo)
        self.assertAlmostEqual(fresh, cc._handoff_turn(300_000, 4000, 5, False, hi, None) + cc._side(34_000, 10, 6000, 5, True, lo))
        self.assertAlmostEqual(stay, cc._side(300_000, 10, 6000, 5, False, hi))

    def test_multiplier_scales_both(self):
        p = cc.PRICES['claude-opus-5-5'][0][1]
        a, b = cc.costs(200_000, 30_000, 4000, 10, 0.02, 5, 1, p)
        x, y = cc.costs(200_000, 30_000, 4000, 10, 0.02, 5, 1, p, mult=1.1)
        self.assertAlmostEqual(x, a * 1.1)
        self.assertAlmostEqual(y, b * 1.1)

    def test_no_hint_until_miss_is_measured(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 100_000, 1000) for i in range(5)])
        msg, line = cc.decide({'transcript_path': path, 'session_id': 'm'}, S, now=now, state={})
        self.assertIsNone(msg)
        self.assertIn('waiting for 10 calls', line)

    def test_reset_ratio(self):
        st = {'chars': 300_000, 'hinted_c': 1_000_000}
        est = dict(S, estimate_without_transcript=True, chars_per_token=3.0, fresh_start_tokens=60_000,
                   reset_ratio=0.01, min_context_tokens=1)
        line = cc.decide({'session_id': 'g'}, est, state=st, env={'CLAUDE_CODE_ENTRYPOINT': 'remote_projects'})[1]
        self.assertIn('hint=0', line)      # not treated as compacted, and not 50k above the last hint


class Prices(unittest.TestCase):
    def test_unpriced_model_says_how_it_is_priced(self):
        msg = cc.fmt_hint(S, 'cli', False, 355000, 30000, 4000, 0.005, 60, 2, 'claude-x-1', 0.85, 0.34, 400000, 'auto')
        self.assertIn('(Anthropic list prices, claude-x-1, priced as claude-opus-5-5)', msg)
        self.assertIn('(Anthropic list prices, claude-sonnet-5)', msg.replace('claude-x-1, priced as claude-opus-5-5', 'claude-sonnet-5'))
        self.assertEqual(cc.rates('claude-sonnet-5', S), (2.00, 2.50, 4.00, 0.20))

    def test_fable_5_1_from_pricing_page(self):
        # https://platform.claude.com/docs/en/about-claude/pricing, checked 2026-12-14
        self.assertEqual(cc.rates('claude-fable-5-1', S), (10.00, 12.50, 20.00, 0.25))


class Settings(unittest.TestCase):
    def test_env_and_plugin_options(self):
        s = cc.load_settings({'CLAUDE_PLUGIN_OPTION_STEPS_AHEAD': '25', 'CACHE_CLIFF_SHOW_TO': 'user',
                              'CLAUDE_PROJECT_DIR': '/nonexistent'})
        self.assertEqual(s['steps_ahead'], 25)
        self.assertEqual(s['show_to'], 'user')


if __name__ == '__main__':
    unittest.main()


class ContextAndTrim(unittest.TestCase):
    def test_window_from_models_overview(self):
        # https://platform.claude.com/docs/en/about-claude/models/overview, checked 2026-12-14
        for m in ('claude-fable-5-2', 'claude-fable-5-1', 'claude-opus-5-5', 'claude-sonnet-5-5', 'claude-haiku-5-5'):
            self.assertEqual(cc.window(m, S), 1_000_000)
        self.assertEqual(cc.window('claude-unknown', S), 0)
        self.assertEqual(cc.window('claude-unknown', dict(S, context_windows={'claude-unknown': 200_000})), 200_000)

    def test_hint_shows_window_and_cache(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        msg = cc.decide({'transcript_path': path}, S, now=now, state={})[0]
        self.assertIn('88.8% of 400,000 tokens; Claude Code compacts at or before that point (auto)', msg)
        self.assertIn('Cache warm, 58 of 60 min left.', msg)
        cold = transcript([(now - 7200 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        msg = cc.decide({'transcript_path': cold}, S, now=now, state={})[0]
        self.assertIn('The cache expired', msg)
        self.assertNotIn('Cache warm', msg)

    def test_statusline(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        line = cc.statusline({'transcript_path': path, 'context_window': {'context_window_size': 1_000_000}},
                             dict(S, compact_window=400_000))
        self.assertTrue(line.startswith('🧗 355,000 / 400,000 until compaction (89%) · window 1,000,000 · cache warm, 58 of 60 min left · next 10: $'), line)
        self.assertIn('waiting', cc.statusline({}, S))

    def bash(self, out, err=''):
        return {'tool_name': 'Bash', 'tool_response': {'stdout': out, 'stderr': err, 'interrupted': False, 'isImage': False}}

    def test_trim_on_by_default_and_can_be_off(self):
        s = dict(S, output_dir=tempfile.mkdtemp())
        self.assertIsNotNone(cc.trim_output(self.bash('x' * 20_000), {}, s, 's'))
        self.assertIsNone(cc.trim_output(self.bash('x' * 20_000), {}, dict(s, trim_big_output=False), 's'))

    def test_trim_saves_whole_output(self):
        d = tempfile.mkdtemp()
        s = dict(S, trim_big_output=True, output_dir=d, trim_collapse_min=0)
        out = ''.join(f'line {i}\n' for i in range(5000))
        r = cc.trim_output(self.bash(out, 'warn'), {}, s, 'sess/../x')
        self.assertLessEqual(len(r['stdout']), 3000 + 300)
        self.assertTrue(r['stdout'].startswith('line 0\n') and r['stdout'].endswith('line 4999\n'))
        self.assertEqual(r['stderr'], 'warn')
        self.assertFalse(r['isImage'])
        path = os.path.join(d, 'sessx-1.txt')
        self.assertIn(f'Full output: {path}', r['stdout'])
        self.assertEqual(open(path).read(), out + '\n--- stderr ---\nwarn')

    def test_trim_only_bash_and_only_big(self):
        s = dict(S, trim_big_output=True, output_dir=tempfile.mkdtemp())
        self.assertIsNone(cc.trim_output(self.bash('short'), {}, s, 's'))
        self.assertIsNone(cc.trim_output(dict(self.bash('x' * 50_000), tool_name='Read'), {}, s, 's'))

    def test_trim_keeps_error_lines_from_the_middle(self):
        # Replay 2026-12-14 (1,093 sessions): head + tail alone kept 20% of error-like lines of cut outputs.
        s = dict(S, output_dir=tempfile.mkdtemp())
        lines = [f'ok {w}' for w in ('alpha', 'beta', 'gamma') * 400]
        lines[600] = 'FAILED tests/t.py::test_b - AssertionError'
        out = '\n'.join(lines)
        r = cc.trim_output(self.bash(out), {}, s, 's')['stdout']
        self.assertIn(S['trim_signal_header'], r)
        self.assertIn('\n601: FAILED tests/t.py::test_b - AssertionError\n', r)
        self.assertNotIn(S['trim_signal_header'], cc.trim_output(self.bash(out), {}, dict(s, trim_signal_lines=0), 's')['stdout'])

    def test_trim_caps_error_lines(self):
        s = dict(S, output_dir=tempfile.mkdtemp(), trim_signal_lines=4, trim_collapse_min=0)
        out = ''.join(f'{"error" if i % 10 == 0 else "fine"} {chr(97 + i % 26)}{i}\n' for i in range(3000))
        r = cc.trim_output(self.bash(out), {}, s, 's')['stdout']
        mid = r.split(S['trim_signal_header'])[1]
        self.assertEqual(mid.count(': error'), 4)
        self.assertIn('…', mid)

    def test_trim_collapses_similar_lines(self):
        s = dict(S, output_dir=tempfile.mkdtemp())
        out = 'start\n' + ''.join(f'Downloading {i}%\n' for i in range(3000)) + 'done\n'
        r = cc.trim_output(self.bash(out), {}, s, 's')['stdout']
        self.assertIn('Downloading 0%  (x3000 similar lines, last: Downloading 2999%)', r)
        self.assertTrue(r.startswith('start\n') and 'done' in r and 'Full output:' in r)

    def test_trim_threshold_and_file_reads(self):
        s = dict(S, output_dir=tempfile.mkdtemp())
        mid = ''.join(f'{chr(97 + i % 26)}{i}\n' for i in range(900))
        self.assertGreater(len(mid), 4000); self.assertLess(len(mid), 10000)
        self.assertIsNotNone(cc.trim_output(self.bash(mid), {}, s, 's'))
        self.assertIsNone(cc.trim_output(self.bash(mid), {}, dict(s, trim_min_chars=10000), 's'))
        for cmd in ('cat a.log', 'cd /x && sed -n 1,900p f.py', 'FOO=1 /bin/cat f | cut -c1-80', 'git log; head -900 f'):
            ev = dict(self.bash(mid), tool_input={'command': cmd})
            self.assertIsNone(cc.trim_output(ev, {}, s, 's'), cmd)
        for cmd in ('cat a.log && pytest -q', 'grep -rn x . | head', 'cd /x && python3 run.py'):
            ev = dict(self.bash(mid), tool_input={'command': cmd})
            self.assertIsNotNone(cc.trim_output(ev, {}, s, 's'), cmd)

    def test_trim_skips_output_claude_code_already_saved(self):
        # Live run 14.12: above ~30,000 characters Claude Code saves the output itself (persistedOutputPath)
        # and the hook gets only its capped stdout; saving that copy would be incomplete.
        s = dict(S, trim_big_output=True, output_dir=tempfile.mkdtemp())
        ev = self.bash('x' * 30_000)
        ev['tool_response'].update(persistedOutputPath='/x/tool-results/a.txt', persistedOutputSize=108894)
        self.assertIsNone(cc.trim_output(ev, {}, s, 's'))

    def test_rule_names_worker_and_work_dir(self):
        r = cc.diet_rule(S)
        self.assertIn('cache-cliff:clean-worker', r)
        self.assertIn('.claude/cache-cliff/work', r)
        self.assertNotIn('clean-worker', cc.diet_rule(dict(S, work_dir='')))


class StatsLine(unittest.TestCase):
    def test_call_cost_from_usage(self):
        u = {'input_tokens': 1_000_000, 'output_tokens': 1_000_000, 'cache_read_input_tokens': 1_000_000,
             'cache_creation': {'ephemeral_5m_input_tokens': 1_000_000, 'ephemeral_1h_input_tokens': 1_000_000}}
        self.assertAlmostEqual(cc.call_cost('claude-opus-5-5', u, S), 4 + 20 + 0.20 + 5 + 8)
        small = {'input_tokens': 1000, 'output_tokens': 1_000_000}
        self.assertAlmostEqual(cc.call_cost('claude-haiku-5-5', small, S), 0.0001 + 0.50)
        big = {'input_tokens': 200_000, 'output_tokens': 1_000_000}
        self.assertAlmostEqual(cc.call_cost('claude-haiku-5-5', big, S), 0.10 + 2.50)
        self.assertIsNone(cc.call_cost('claude-unknown', small, S))

    def test_line_after_reply(self):
        now = time.time()
        calls = [(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)]
        path = transcript(calls)
        line = cc.stats_line({'transcript_path': path}, S, {'turn_at': now - 90}, now=now, env=CLEAN)
        self.assertTrue(line.startswith('🧗 355,000 tokens · compacts at 400,000 (auto), 89% used · window 1,000,000 · cache warm until '), line)
        self.assertIn(' · this turn $', line)
        self.assertIn(' · session $', line)
        self.assertIn(' · next 10: $', line)
        self.assertIsNone(cc.stats_line({'transcript_path': path}, dict(S, stats_line=False), {}, now=now))
        self.assertIsNone(cc.stats_line({}, S, {}, now=now))

    def test_turn_is_calls_after_prompt(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        every = cc.all_calls(path)
        want = sum(cc.call_cost(m, u, S) for at, m, u in every if at >= now - 90)
        line = cc.stats_line({'transcript_path': path}, S, {'turn_at': now - 90}, now=now, env=CLEAN)
        self.assertIn(f'this turn {cc.money(want)}', line)

    def test_session_counts_every_compaction_segment(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)], compact_at=7)
        self.assertEqual(len(cc.all_calls(path)), 14)
        self.assertEqual(len(cc.read_usage(path)[0]), 7)


class CompactWindow(unittest.TestCase):
    def env(self, user=None, project=None, **e):
        home, proj = tempfile.mkdtemp(), tempfile.mkdtemp()
        for root, data in ((home, user), (proj, project)):
            if data is not None:
                os.makedirs(os.path.join(root, '.claude'))
                with open(os.path.join(root, '.claude', 'settings.json'), 'w') as f: json.dump(data, f)
        return dict(e, HOME=home, CLAUDE_PROJECT_DIR=proj)

    def test_auto_is_400k_on_1m_models(self):
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, self.env()), (400_000, 'auto'))

    def test_env_wins(self):
        e = self.env(user={'autoCompactWindow': 600000}, CLAUDE_CODE_AUTO_COMPACT_WINDOW='1M')
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (1_000_000, 'CLAUDE_CODE_AUTO_COMPACT_WINDOW'))

    def test_model_setting_over_top_level_and_project_over_user(self):
        e = self.env(user={'autoCompactWindow': 300000},
                     project={'autoCompactWindow': 250000, 'modelSettings': {'claude-opus-5-5': {'autoCompactWindow': 700000}}})
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (700_000, 'autoCompactWindow'))
        self.assertEqual(cc.compact_window('claude-sonnet-5-5', S, e), (250_000, 'autoCompactWindow'))

    def test_disable_1m_and_cap_and_override(self):
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, self.env(CLAUDE_CODE_DISABLE_1M_CONTEXT='1')),
                         (200_000, 'CLAUDE_CODE_DISABLE_1M_CONTEXT'))
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, self.env(CLAUDE_CODE_AUTO_COMPACT_WINDOW='5M'))[0], 1_000_000)
        self.assertEqual(cc.compact_window('claude-opus-5-5', dict(S, compact_window=300000), self.env()),
                         (300_000, 'your setting'))
        self.assertEqual(cc.compact_window('claude-unknown', S, self.env()), (0, ''))

    def test_disable_1m_caps_every_value_at_200k(self):
        e = self.env(CLAUDE_CODE_DISABLE_1M_CONTEXT='1', CLAUDE_CODE_AUTO_COMPACT_WINDOW='500000')
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (200_000, 'CLAUDE_CODE_AUTO_COMPACT_WINDOW'))
        e = self.env(user={'autoCompactWindow': 150000}, CLAUDE_CODE_DISABLE_1M_CONTEXT='1')
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (150_000, 'autoCompactWindow'))
        e = self.env(CLAUDE_CODE_DISABLE_1M_CONTEXT='1', DISABLE_AUTO_COMPACT='1')
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (200_000, 'auto-compact off'))


class Subagents(unittest.TestCase):
    def test_counts_types_and_cost(self):
        now = time.time()
        main = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        sub = main[:-len('.jsonl')] + '/subagents'
        os.makedirs(sub)
        for i, kind in enumerate(['cache-cliff:clean-worker', 'cache-cliff:clean-worker', 'Explore']):
            u = {'input_tokens': 1000, 'output_tokens': 100}
            with open(f'{sub}/agent-{i}.jsonl', 'w') as f:
                f.write(json.dumps({'type': 'assistant', 'isSidechain': True, 'timestamp': iso(now - 50),
                                    'message': {'id': f's{i}', 'model': 'claude-haiku-5-5', 'usage': u}}) + '\n')
            with open(f'{sub}/agent-{i}.meta.json', 'w') as f: json.dump({'agentType': kind}, f)
        runs = cc.subagents(main, S)
        self.assertEqual(sorted(r[0] for r in runs), ['Explore', 'cache-cliff:clean-worker', 'cache-cliff:clean-worker'])
        one = cc.call_cost('claude-haiku-5-5', {'input_tokens': 1000, 'output_tokens': 100}, S)
        line = cc.stats_line({'transcript_path': main}, S, {'turn_at': now - 90}, now=now, env=CLEAN)
        self.assertIn(f'subagents 3 (2 cache-cliff:clean-worker, 1 Explore) {cc.money(3 * one)}', line)


class CompactOff(unittest.TestCase):
    def test_auto_compact_off_shows_window(self):
        e = CompactWindow.env(None, user={'autoCompactEnabled': False})
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (1_000_000, 'auto-compact off'))
        e = CompactWindow.env(None, DISABLE_AUTO_COMPACT='1')
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, e), (1_000_000, 'auto-compact off'))


class Handoff(unittest.TestCase):
    def test_advice_is_a_setting(self):
        self.assertIn('/clear', cc.advice('cli', S))
        self.assertIn('new thread', cc.advice('project', S))
        self.assertIn('without asking', cc.advice('project', S))           # project_handoff: self (default)
        self.assertIn('coordinator', cc.advice('project', S))
        self.assertNotIn('without asking', cc.advice('project', dict(S, project_handoff='advise')))
        self.assertIn('new thread', cc.advice('project', dict(S, project_handoff='advise')))
        self.assertEqual(cc.advice('cli', dict(S, advice_cli='Mine.')), 'Mine.')
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        msg = cc.decide({'transcript_path': path}, dict(S, advice_cli='Do X.'), now=now, state={})[0]
        self.assertTrue(msg.endswith('Do X.'))

    def test_handoff_prompt_uses_settings(self):
        p = cc.handoff_prompt(dict(S, handoff_tokens=2000, work_dir='notes'))
        self.assertIn('under 2000 tokens', p)
        self.assertIn('/notes/handoff-', p)
        self.assertEqual(cc.handoff_prompt(dict(S, handoff_prompt='Short {handoff_tokens}.')), 'Short 4000.')

    def test_handoff_file_is_unique_and_never_overwritten(self):
        d = tempfile.mkdtemp()
        s = dict(S, work_dir=d)
        now = time.mktime((2026, 12, 14, 9, 5, 0, 0, 0, -1))
        p1 = cc.handoff_path(s, 'abcdef123456', now)
        self.assertEqual(os.path.basename(p1), 'handoff-2026-12-14-0905-abcdef12.md')
        open(p1, 'w').close()
        p2 = cc.handoff_path(s, 'abcdef123456', now)
        self.assertEqual(os.path.basename(p2), 'handoff-2026-12-14-0905-abcdef12-2.md')
        open(p2, 'w').close()
        self.assertTrue(cc.handoff_path(s, 'abcdef123456', now).endswith('-3.md'))
        self.assertIn(os.path.join(d, 'handoff-latest.md'), cc.handoff_prompt(s, 'abcdef123456', now))
        self.assertNotIn('latest', cc.handoff_prompt(dict(s, handoff_latest=''), 'x', now))
        self.assertTrue(cc.handoff_path(dict(s, handoff_file='h-{session}.txt'), 's1').endswith('/h-s1.txt'))


class Texts(unittest.TestCase):
    def test_every_text_is_a_setting(self):
        for k in ('hint_text', 'hint_cold_text', 'hint_warm_text', 'hint_share_text', 'hint_measured_text',
                  'hint_estimate_text', 'hint_unsized_text', 'cache_warm_text', 'cache_expired_text', 'diet_rule',
                  'worker_note', 'nudge_text', 'trim_marker', 'stats_texts', 'handoff_prompt',
                  'advice_cli', 'advice_project', 'advice_project_self', 'estimate_error'):
            self.assertIn(k, cc.DEFAULTS, k)

    def test_own_texts_are_used_and_bad_fields_fall_back(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        msg = cc.decide({'transcript_path': path}, dict(S, hint_text='{tokens} | {stay}'), now=now, state={})[0]
        self.assertRegex(msg, r'^355,000 \| \$\d')
        msg = cc.decide({'transcript_path': path}, dict(S, hint_text='{nope}'), now=now, state={})[0]
        self.assertIn('Each step re-reads 355,000 tokens', msg)
        self.assertIn('Bash: 5', cc.diet_nudge({'tool_name': 'Bash'}, {'chars': 1}, dict(S, nudge_text='{tool}: {long}', long_output_chars=5), 20_000))

    def test_trim_keep_and_marker(self):
        r = {'stdout': 'a' * 100 + 'b' * 20_000 + 'c' * 100, 'stderr': ''}
        s = dict(S, output_dir=tempfile.mkdtemp(), trim_keep_chars=100, trim_marker='<cut {omitted}>')
        out = cc.trim_output({'tool_name': 'Bash', 'tool_response': r}, {}, s, 's')['stdout']
        self.assertEqual(out, 'a' * 100 + '\n<cut 20,000>\n' + 'c' * 100)

    def test_stats_parts_order_and_texts(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        s = dict(S, stats_parts=['turn', 'context'], stats_separator=' | ', stats_texts={'prefix': '', 'context': '{tokens} tok'})
        line = cc.stats_line({'transcript_path': path}, s, {}, now, CLEAN)
        self.assertTrue(line.startswith('this turn $'), line)
        self.assertIn(' | 355,000 tok', line)


class SettingsSources(unittest.TestCase):
    def test_precedence_and_report(self):
        home, proj = tempfile.mkdtemp(), tempfile.mkdtemp()
        os.makedirs(os.path.join(home, '.claude')); os.makedirs(os.path.join(proj, '.claude'))
        with open(os.path.join(home, '.claude', 'cache-cliff.json'), 'w') as f: json.dump({'steps_ahead': 5, 'handoff_tokens': 3000}, f)
        with open(os.path.join(proj, '.claude', 'cache-cliff.json'), 'w') as f: json.dump({'steps_ahead': 6}, f)
        with open(os.path.join(home, '.claude', 'settings.json'), 'w') as f:
            json.dump({'pluginConfigs': {'cache-cliff@cache-cliff': {'options': {'min_context_tokens': 50000, 'stats_line': False}}}}, f)
        env = {'HOME': home, 'CLAUDE_PROJECT_DIR': proj, 'CACHE_CLIFF_HANDOFF_TOKENS': '2500'}
        src = cc.load_settings_sources(env)
        self.assertEqual(src['steps_ahead'], (6, '<project>/.claude/cache-cliff.json'))
        self.assertEqual(src['handoff_tokens'], (2500, 'env CACHE_CLIFF_HANDOFF_TOKENS'))
        self.assertEqual(src['min_context_tokens'], (50000, 'plugin options'))
        self.assertEqual(src['stats_line'], (False, 'plugin options'))
        self.assertEqual(src['show_to'], ('auto', 'default'))
        r = cc.fmt_settings_report(env)
        self.assertIn('| `steps_ahead` | `6` | <project>/.claude/cache-cliff.json |', r)
        self.assertIn('(`/plugin` → Installed → cache-cliff → Configure options)', r)

    def test_defaults_on(self):
        for k in ('trim_big_output', 'stats_line', 'output_diet'): self.assertIs(cc.DEFAULTS[k], True, k)
        self.assertNotIn('on_hint', cc.DEFAULTS)
        self.assertTrue(cc.DEFAULTS['work_dir'])


EXAMPLE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'docs', 'handoff-example.md')


class StrictFiles(unittest.TestCase):
    def setUp(self):
        with open(EXAMPLE) as f: self.ok = f.read()

    def test_example_is_valid(self):
        self.assertEqual(cc.validate_doc(self.ok, S, 'handoff'), [])
        self.assertEqual(cc.doc_kind(self.ok), 'handoff')

    def bad(self, t):
        return ' | '.join(cc.validate_doc(t, S, 'handoff'))

    def test_each_rule(self):
        self.assertIn('frontmatter block', self.bad('# Goal\nx'))
        self.assertIn('frontmatter keys must be exactly', self.bad(self.ok.replace('model: claude-opus-5-5\n', '')))
        self.assertIn('frontmatter "session" is empty', self.bad(self.ok.replace('session: 9bcc7a21-56d6-49a1-8e52-2c7016a580ad', 'session:')))
        self.assertIn('headers must be exactly', self.bad(self.ok.replace('# Done', '# Finished')))
        self.assertIn('headers must be exactly', self.bad(self.ok.replace('# Open questions\n\nnone\n', '')))
        self.assertIn('"# Goal" still has the "<fill in" placeholder', self.bad(self.ok.replace('Make every', '<fill in: x> Make every')))
        self.assertIn('"# Goal" is required', self.bad(self.ok.replace('Make every cache-cliff output a documented, tested setting with a strict format.', 'none')))
        self.assertIn('"# Open questions" is empty', self.bad(self.ok.replace('# Open questions\n\nnone', '# Open questions\n')))
        self.assertIn('"# Left" must be a numbered list', self.bad(self.ok.replace('1. Add', 'Add')))
        self.assertIn('"# Commands" must put each command', self.bad(self.ok.replace('```bash\n', '').replace('```\n', '')))
        self.assertIn('"# Next step" must be exactly one line (2 now)', self.bad(self.ok.replace('load_settings_sources.', 'load_settings_sources.\nThen push.')))
        self.assertIn('the limit is 100', ' '.join(cc.validate_doc(self.ok, dict(S, handoff_tokens=100), 'handoff')))

    def test_header_inside_code_block_is_not_a_header(self):
        t = self.ok.replace('claude plugin validate --strict .', '# not a header')
        self.assertEqual(cc.validate_doc(t, S, 'handoff'), [])

    def test_check_written_blocks_then_copies_latest(self):
        d = tempfile.mkdtemp()
        p = os.path.join(d, 'handoff-x.md')
        with open(p, 'w') as f: f.write(self.ok.replace('1. Add', 'Add'))
        st, ev = {}, {'tool_name': 'Edit', 'tool_input': {'file_path': p}}
        out = cc.check_written(ev, S, st)
        self.assertEqual(out['decision'], 'block')
        self.assertIn(f'cache-cliff: {p} does not match the handoff format', out['reason'])
        self.assertIn('"# Left" must be a numbered list', out['reason'])
        for _ in range(2): cc.check_written(ev, S, st)
        self.assertIn('still not in the required format after 3 attempts', cc.check_written(ev, S, st)['systemMessage'])
        with open(p, 'w') as f: f.write(self.ok)
        self.assertIsNone(cc.check_written(ev, S, st))
        with open(os.path.join(d, 'handoff-latest.md')) as f: self.assertEqual(f.read(), self.ok)
        self.assertIsNone(cc.check_written({'tool_name': 'Write', 'tool_input': {'file_path': EXAMPLE + '.none'}}, S, {}))

    def test_handoff_prompt_creates_file_from_template(self):
        d = tempfile.mkdtemp()
        p = cc.handoff_prompt(dict(S, work_dir=d), 'abcdef123456', env={'HOME': d, 'CLAUDE_PROJECT_DIR': d})
        path = re.search(r'created (\S+) with', p).group(1)
        with open(path) as f: t = f.read()
        fm, secs = cc.split_doc(t)
        self.assertEqual([k for k, _ in fm], ['cache_cliff_handoff', 'created', 'session', 'project_dir', 'model', 'context_tokens'])
        self.assertEqual(dict(fm)['session'], 'abcdef123456')
        self.assertRegex(dict(fm)['created'], r'^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$')
        self.assertEqual([h for h, _ in secs], ['Goal', 'Done', 'Left', 'Key files', 'Commands', 'Decisions and constraints', 'Open questions', 'Next step'])
        self.assertIn('still has the "<fill in" placeholder', ' '.join(cc.validate_doc(t, S, 'handoff')))

    def test_worker_start_reply_and_file(self):
        d = tempfile.mkdtemp()
        s, st = dict(S, work_dir=d), {}
        msg = cc.worker_start({'agent_id': 'a1b2c3d4e5', 'session_id': 's', 'cwd': d}, s, st)
        path = st['workers']['a1b2c3d4e5']
        self.assertIn(f'write your full result into {path}', msg)
        self.assertRegex(os.path.basename(path), r'^result-\d{4}-\d\d-\d\d-\d{4}-a1b2c3d4\.md$')
        self.assertNotEqual(cc.worker_path(s, 'a1b2c3d4e5', cwd=d), path)          # never reused
        stop = lambda m: cc.check_worker_stop({'agent_id': 'a1b2c3d4e5', 'last_assistant_message': m}, s, st)
        self.assertIn('the result file is not valid', stop(f'File: {path}\nDone.')['reason'])
        with open(path) as f: t = f.read()
        t = re.sub(r'<fill in[^>]*>', 'none', t).replace('# Task\n\nnone', '# Task\n\nCount lines.').replace('# Result\n\nnone', '# Result\n\n42 lines.')
        with open(path, 'w') as f: f.write(t)
        self.assertIsNone(stop(f'File: {path}\n42 lines.'))
        self.assertIn('first line must be exactly', stop('Here is the result')['reason'])
        st['retries'] = {}
        self.assertIn('at most 5', stop(f'File: {path}\n' + '\n'.join('x' for _ in range(6)))['reason'])
        self.assertIn('at most 600', stop(f'File: {path}\n' + 'x' * 601)['reason'])


class ConfigSchema(unittest.TestCase):
    def test_schema_file_is_generated_from_defaults(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, 'schemas', 'cache-cliff.schema.json')) as f:
            self.assertEqual(json.load(f), json.loads(json.dumps(cc.config_schema())))
        self.assertEqual(set(cc.config_schema()['properties']), set(cc.DEFAULTS))

    def test_removed_strict_settings_are_ignored(self):
        # strict mode was removed in 0.2.9; old settings files must still load without errors
        home = tempfile.mkdtemp(); os.makedirs(os.path.join(home, '.claude'))
        with open(os.path.join(home, '.claude', 'cache-cliff.json'), 'w') as f:
            json.dump({'on_hint': 'strict', 'strict_on': 'cache_expired', 'block_on': 'any_hint', 'strict_text': ' x'}, f)
        env = {'HOME': home, 'CLAUDE_PROJECT_DIR': tempfile.mkdtemp(), 'CACHE_CLIFF_ON_HINT': 'block'}
        s = cc.load_settings(env)
        self.assertEqual(cc.CONFIG_ERRORS, [])
        for k in cc.REMOVED: self.assertNotIn(k, s)

    def test_invalid_values_are_skipped_and_reported(self):
        home = tempfile.mkdtemp(); os.makedirs(os.path.join(home, '.claude'))
        with open(os.path.join(home, '.claude', 'cache-cliff.json'), 'w') as f:
            json.dump({'show_to': 'stop', 'steps_ahead': 'ten', 'nope': 1, 'stats_parts': ['turn', 'x'], 'handoff_tokens': 3000}, f)
        env = {'HOME': home, 'CLAUDE_PROJECT_DIR': tempfile.mkdtemp(), 'CACHE_CLIFF_MIN_CONTEXT_TOKENS': 'abc'}
        s = cc.load_settings(env)
        self.assertEqual((s['show_to'], s['steps_ahead'], s['handoff_tokens']), ('auto', 10, 3000))
        self.assertEqual(cc.CONFIG_ERRORS, [
            '~/.claude/cache-cliff.json: "show_to" must be one of auto, user, model, both (got "stop")',
            '~/.claude/cache-cliff.json: "steps_ahead" must be a number (got "ten")',
            '~/.claude/cache-cliff.json: unknown setting "nope"',
            '~/.claude/cache-cliff.json: "stats_parts" items must be among context, compacted, cache, turn, session, subagents, next, agents, files',
            'env CACHE_CLIFF_MIN_CONTEXT_TOKENS: "min_context_tokens" must be a number (got "abc")'])
        self.assertIn('**Ignored, not valid:**', cc.fmt_settings_report(env))

    def test_broken_json_is_reported(self):
        home = tempfile.mkdtemp(); os.makedirs(os.path.join(home, '.claude'))
        with open(os.path.join(home, '.claude', 'cache-cliff.json'), 'w') as f: f.write('{"a": ')
        cc.load_settings({'HOME': home, 'CLAUDE_PROJECT_DIR': home})
        self.assertTrue(cc.CONFIG_ERRORS[0].startswith('~/.claude/cache-cliff.json: not valid JSON ('))


class Handback(unittest.TestCase):
    def test_report_through_subagent_handback_is_checked(self):
        d = tempfile.mkdtemp()
        s, st = dict(S, work_dir=d), {}
        cc.worker_start({'agent_id': 'h1', 'session_id': 's', 'cwd': d}, s, st)
        path = st['workers']['h1']
        with open(path) as f: t = f.read()
        t = re.sub(r'<fill in[^>]*>', 'none', t).replace('# Task\n\nnone', '# Task\n\nX.').replace('# Result\n\nnone', '# Result\n\nY.')
        with open(path, 'w') as f: f.write(t)
        ev = lambda m: {'agent_type': 'cache-cliff:clean-worker', 'agent_id': 'h1', 'tool_name': 'SubagentHandback', 'tool_input': {'message': m}}
        out = cc.check_handback(ev('Done, see the file.'), s, st)
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn('first line must be exactly', out['hookSpecificOutput']['permissionDecisionReason'])
        self.assertIsNone(cc.hook_output_problems('PreToolUse', out))
        self.assertIsNone(cc.check_handback(ev(f'File: {path}\nY.'), s, st))
        self.assertIsNone(cc.check_worker_stop({'agent_id': 'h1', 'last_assistant_message': ''}, s, st))   # already checked
        self.assertIsNone(cc.check_handback(dict(ev('bad'), agent_type='Explore'), s, {}))                    # other agents untouched


class HandoffReply(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.path.join(self.d, 'handoff-2026-12-14-1238-2d0ac79e.md')
        with open(self.path, 'w') as f: f.write('x')

    def test_live_reply_of_14_12_is_flagged(self):
        """Haiku 5.5 live run 14.12: line 1 started with a wrong path and a correction, not the bare path."""
        msg = f'/Users/x/cache-cliff/... no: the file is at {self.path}\n\nNext step: Ask the user which total they mean.'
        bad = cc.check_handoff_reply(msg, S, self.path)
        self.assertEqual(len(bad), 1)
        self.assertIn('line 1 must be exactly', bad[0])

    def test_bare_path_and_next_step_pass(self):
        self.assertEqual(cc.check_handoff_reply(f'{self.path}\nNext step: ask.', S, self.path), [])
        self.assertEqual(cc.check_handoff_reply(f'`{self.path}`', S, self.path), [])

    def test_other_problems(self):
        self.assertIn('empty', cc.check_handoff_reply('', S, self.path)[0])
        self.assertIn('at most 2', cc.check_handoff_reply(f'{self.path}\na\nb', S, self.path)[0])
        self.assertIn('does not exist', cc.check_handoff_reply('/nope/h.md', S)[0])

    def test_stop_blocks_then_gives_up_and_clears(self):
        st = {'handoff': self.path}
        ev = {'last_assistant_message': 'Saved it.'}
        for _ in range(S['validate_retries']):
            out = cc.check_handoff_stop(ev, S, st)
            self.assertEqual(out['decision'], 'block')
            self.assertIsNone(cc.hook_output_problems('Stop', out))
        out = cc.check_handoff_stop(ev, S, st)
        self.assertIn('the handoff reply', out['systemMessage'])
        self.assertNotIn('handoff', st)
        self.assertIsNone(cc.check_handoff_stop(ev, S, st))     # no pending handoff: nothing to check

    def test_handoff_prompt_records_the_path(self):
        st = {}
        cc.handoff_prompt(dict(S, work_dir=self.d), 'abcdef12-x', env={'HOME': self.d, 'CLAUDE_PROJECT_DIR': self.d}, state=st)
        self.assertTrue(os.path.exists(st['handoff']))
        self.assertTrue(st['handoff'].startswith(self.d))


class EstimateModel(unittest.TestCase):
    def ev(self, **kw): return dict({'session_id': 's', 'transcript_path': ''}, **kw)

    def test_no_transcript_uses_remembered_model_not_default(self):
        """Live run 14.12: a resumed Haiku session's first prompt was logged as model=claude-opus-5-5 (default_model)."""
        st = {'chars': 10366, 'model': 'claude-haiku-5-5'}
        _, line = cc.decide(self.ev(), dict(S, min_context_tokens=10**9), state=st)
        self.assertIn('model=claude-haiku-5-5', line)

    def test_unknown_model_is_labelled_unknown(self):
        st = {'chars': 10366}
        _, line = cc.decide(self.ev(), dict(S, min_context_tokens=10**9), state=st)
        self.assertIn('model=unknown', line)
        self.assertNotIn(S['default_model'], line)

    def test_model_is_remembered_from_payloads(self):
        st = {}
        cc.remember_model({'model': 'claude-haiku-5-5[1m]'}, st)
        self.assertEqual(st['model'], 'claude-haiku-5-5')
        cc.remember_model({}, st)
        self.assertEqual(st['model'], 'claude-haiku-5-5')


class WorkerModel(unittest.TestCase):
    def ev(self, model=None, agent='cache-cliff:clean-worker'):
        ti = {'subagent_type': agent, 'prompt': 'x', 'description': 'd'}
        if model is not None: ti['model'] = model
        return {'tool_name': 'Agent', 'tool_input': ti}

    def test_default_when_none_named(self):
        upd, asked, used = cc.worker_model(self.ev(), S)
        self.assertEqual((upd['model'], asked, used), ('sonnet', '', 'sonnet'))
        self.assertEqual(upd['prompt'], 'x')

    def test_clamped_to_range(self):
        s = dict(S, worker_model_min='sonnet', worker_model_max='sonnet')
        self.assertEqual(cc.worker_model(self.ev('haiku'), s)[0]['model'], 'sonnet')
        self.assertEqual(cc.worker_model(self.ev('fable'), S)[0]['model'], 'opus')
        self.assertEqual(cc.worker_model(self.ev('claude-fable-5-2'), S)[2], 'opus')

    def test_in_range_and_other_agents_untouched(self):
        self.assertIsNone(cc.worker_model(self.ev('haiku'), S)[0])
        self.assertIsNone(cc.worker_model(self.ev('opus'), S)[0])
        self.assertEqual(cc.worker_model(self.ev('fable', agent='Explore'), S), (None, None, None))
        self.assertIsNone(cc.worker_model(self.ev(), dict(S, worker_model_default=''))[0])   # caller's model

    def test_caller_option_means_callers_model(self):
        # plugin options cannot hold an empty value, so 'caller' stands for ''
        s = cc.load_settings({'HOME': tempfile.mkdtemp(), 'CLAUDE_PLUGIN_OPTION_WORKER_MODEL_DEFAULT': 'caller'})
        self.assertEqual(s['worker_model_default'], '')
        self.assertIsNone(cc.worker_model(self.ev(), s)[0])

    def test_reversed_range_and_output_shape(self):
        self.assertEqual(cc.worker_model_range(dict(S, worker_model_min='opus', worker_model_max='haiku')), ('haiku', 'opus'))
        upd = cc.worker_model(self.ev(), S)[0]
        out = {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': upd}}
        self.assertIsNone(cc.hook_output_problems('PreToolUse', out))
        self.assertIsNotNone(cc.hook_output_problems('PreToolUse', {'hookSpecificOutput': {'hookEventName': 'PreToolUse', 'updatedInput': {}}}))

    def test_rule_names_the_range(self):
        r = cc.diet_rule(dict(S, worker_model_min='sonnet', worker_model_default='opus'))
        self.assertIn('between sonnet and opus and uses opus', r)
        self.assertNotIn('Choose its model', cc.diet_rule(dict(S, worker_note='')))


class StatsWithoutTranscript(unittest.TestCase):
    """Claude Projects threads have no transcript; the stats line used to return None there (measured 14.12)."""
    def test_estimated_line(self):
        now = 1797244800.0
        line = cc.stats_line({'transcript_path': ''}, S, {'chars': 22000, 'last': now, 'model': 'claude-opus-5-5'}, now=now, env={})
        self.assertRegex(line, r'^🧗 ESTIMATE \(no transcript\) 102,866 tokens · compacts at 400,000 \(auto\), 26% used · window 1,000,000 · cache warm until \d\d:\d\d( UTC)? · '
                               r'next 10: \$0\.34 here / \$1\.03 fresh$')
        self.assertNotIn('this turn', line)
        self.assertNotIn('session', line)

    def test_no_prices_before_the_model_is_known(self):
        # 14.12 Projects: the first prompt was priced as Opus ($0.25), the next as Haiku ($0.01)
        now = 1797244800.0
        line = cc.stats_line({'transcript_path': ''}, S, {'chars': 22000, 'last': now}, now=now, env={})
        self.assertTrue(line.endswith(' · cost after the first reply'), line)
        self.assertNotIn('$', line)

    def test_short_style(self):
        now = 1797244800.0
        st = {'chars': 22000, 'last': now, 'model': 'claude-haiku-5-5'}
        line = cc.stats_line({'transcript_path': ''}, dict(S, stats_style='short', time_zone='Asia/Jerusalem'), st, now=now, env={})
        self.assertRegex(line, r'^🧗 Est\. \d+K/\d+K \(\d+%\) · cache till \d\d:\d\d · 10 steps \$[\d.]+ · new \$[\d.]+$')

    def test_in_reply_shows_ttl_and_cold_price(self):
        # 14.12 Projects: made at the prompt (14:35) as "cache till 14:40", read at 14:47 with the warm price
        now = 1797244800.0
        st = {'chars': 400000, 'last': now, 'model': 'claude-opus-5-5'}
        s = dict(S, stats_style='short', time_zone='Asia/Jerusalem', cache_ttl_minutes=5)
        warm = cc.stats_line({'transcript_path': ''}, s, dict(st), now=now, env={})
        line = cc.stats_line({'transcript_path': ''}, s, dict(st), now=now, env={}, in_reply=True)
        self.assertRegex(line, r'^🧗 Est\. \d+K/\d+K \(\d+%\) · cache 5 min, then cold · 10 steps \$[\d.]+ · new \$[\d.]+$')
        self.assertNotIn('till', line)
        price = lambda l: float(l.split(' steps $')[1].split(' ')[0])
        self.assertGreater(price(line), price(warm))
        new = lambda l: float(l.rsplit('new $', 1)[1])
        self.assertGreater(new(line), new(warm))   # the handoff turn is written here: cold after the TTL too

    def test_in_reply_keeps_warm_price_with_1h_ttl(self):
        now = 1797244800.0
        st = {'chars': 400000, 'last': now, 'model': 'claude-opus-5-5'}
        s = dict(S, stats_style='short')     # no transcript: the subscription default, 1 hour
        warm = cc.stats_line({'transcript_path': ''}, s, dict(st), now=now, env={})
        line = cc.stats_line({'transcript_path': ''}, s, dict(st), now=now, env={}, in_reply=True)
        self.assertRegex(line, r' · cache ≥ \d\d:\d\d( UTC)? · ')
        self.assertEqual(line.split(' · ', 2)[2], warm.split(' · ', 2)[2])

    def test_payoff_after_one_step_has_its_own_text(self):
        args = dict(where='project', est=False, c=283000, S=81000, H=4000, miss=0.02, ttl=5, pause=0, model='claude-opus-5-5',
                    stay=1.0, fresh=0.5, cw=0, src='window')
        one = cc.fmt_hint(S, payoff=1, **args)
        self.assertIn('A fresh session is cheaper from the next step.', one)
        self.assertNotIn('pays off after', one)
        self.assertIn('pays off after 3 steps;', cc.fmt_hint(S, payoff=3, **args))

    def test_off_or_nothing_counted(self):
        ev, now = {'transcript_path': ''}, 1797244800.0
        self.assertIsNone(cc.stats_line(ev, dict(S, estimate_without_transcript=False), {'chars': 22000}, now=now, env={}))
        self.assertIsNone(cc.stats_line(ev, S, {}, now=now, env={}))
        self.assertIsNone(cc.stats_line(ev, dict(S, stats_line=False), {'chars': 22000}, now=now, env={}))


class StatsInReply(unittest.TestCase):
    def test_turn_agents_and_files_in_short_line(self):
        d = dict(c=136_000, cw=384_000, src='auto', win=500_000, turn=None, total=None, unpriced=0, runs=0, kinds=[],
                 runs_usd=0, until='16:30', warm=True, est=True, compacted=None, ttl=60, in_reply=True, stay=0.42,
                 fresh=0.89, agents=['sonnet', 'haiku'], files=2)
        s = dict(S, stats_style='short')
        self.assertEqual(cc.fmt_stats(s, d),
                         '🧗 Est. 136K/384K (35%) · cache ≥ 16:30 · 10 steps $0.42 · new $0.89 · 1 haiku, 1 sonnet · 2 files')
        self.assertEqual(cc.fmt_stats(s, dict(d, agents=[], files=1)),
                         '🧗 Est. 136K/384K (35%) · cache ≥ 16:30 · 10 steps $0.42 · new $0.89 · 1 file')

    def test_session_counts_with_this_turns_share(self):
        d = dict(c=136_000, cw=384_000, src='auto', win=500_000, turn=None, total=None, unpriced=0, runs=0, kinds=[],
                 runs_usd=0, until='16:30', warm=True, est=True, compacted=None, ttl=60, in_reply=True, stay=0.42,
                 fresh=0.89, agents={'sonnet': 2, 'haiku': 1}, agents_turn=1, files=3, files_turn=0)
        self.assertTrue(cc.fmt_stats(dict(S, stats_style='short'), d).endswith(' · 1 haiku, 2 sonnet (+1) · 3 files'))
        self.assertTrue(cc.fmt_stats(dict(S, stats_style='full'), d).endswith(
            ' · agents this session: 1 haiku, 2 sonnet (+1 this turn) · 3 tool outputs saved to a file this session'))
        old = dict(S, stats_style='short', stats_texts={'short_agents': '{models}'})     # a custom text without {turn}
        self.assertIn(' · 1 haiku, 2 sonnet · ', cc.fmt_stats(old, d))

    """Projects, 15.12: a sonnet run and a trimmed output showed only in the PostToolUse update and were gone from
    the next turn's line. The counts are per session now, kept in the state file across turns."""
    def test_counts_survive_the_next_prompt(self):
        import subprocess, tempfile
        d = tempfile.mkdtemp()
        e = {k: v for k, v in os.environ.items() if not k.startswith(('CACHE_CLIFF_', 'CLAUDE_PLUGIN_OPTION_', 'CLAUDE_CODE_'))}
        e.update(HOME=d, CLAUDE_CODE_ENTRYPOINT='remote_projects')
        def hook(mode, **ev):
            r = subprocess.run([sys.executable, cc.__file__, mode], capture_output=True, text=True, env=e, cwd=d,
                               input=json.dumps(dict(ev, session_id='cnt', transcript_path='', model='claude-opus-5-5')))
            return r.stdout
        hook('prompt', hook_event_name='UserPromptSubmit', prompt='x' * 30000)
        hook('tool', hook_event_name='PostToolUse', tool_name='Agent',
             tool_input={'subagent_type': 'cache-cliff:clean-worker', 'prompt': 'p'}, tool_response='done')   # default: sonnet
        hook('tool', hook_event_name='PostToolUse', tool_name='Agent', tool_input={'model': 'haiku', 'prompt': 'p'}, tool_response='ok')
        hook('tool', hook_event_name='PostToolUse', tool_name='Bash', tool_input={'command': 'make build'},
             tool_response={'stdout': 'line\n' * 20_000, 'stderr': ''})
        with open(os.path.join(d, '.claude', 'cache-cliff', 'cnt.json')) as f: st = json.load(f)
        self.assertEqual((st['session_agents'], st['session_files']), ({'sonnet': 1, 'haiku': 1}, 1))
        out = json.loads(hook('prompt', hook_event_name='UserPromptSubmit', prompt='next'))
        line = out['hookSpecificOutput']['additionalContext']
        self.assertIn(' · 1 haiku, 1 sonnet · 1 file', line)       # still there, without a "+N" for this turn
        self.assertNotIn('(+', line)

    """Projects does not show the Stop hook's systemMessage (measured 2026-12-14): Claude gets the line at each prompt."""
    def run_prompt(self, env, settings=None):
        import subprocess, tempfile
        d = tempfile.mkdtemp()
        e = {k: v for k, v in os.environ.items() if not k.startswith(('CACHE_CLIFF_', 'CLAUDE_PLUGIN_OPTION_', 'CLAUDE_CODE_'))}
        e.update(env, HOME=d)
        if settings is not None:
            os.makedirs(os.path.join(d, '.claude'), exist_ok=True)
            with open(os.path.join(d, '.claude', 'cache-cliff.json'), 'w') as f: json.dump(settings, f)
        r = subprocess.run([sys.executable, cc.__file__, 'prompt'], input=json.dumps(
            {'session_id': 'sir', 'hook_event_name': 'UserPromptSubmit', 'transcript_path': '', 'prompt': 'x' * 30000}),
            capture_output=True, text=True, env=e, cwd=d)
        return r.stdout

    def test_projects_gets_the_line(self):
        out = json.loads(self.run_prompt({'CLAUDE_CODE_ENTRYPOINT': 'remote_projects'}))
        ctx = out['hookSpecificOutput']['additionalContext']
        self.assertRegex(ctx, r'once per turn: at the end of your last message.*: 🧗 ESTIMATE \(no transcript\) ')
        self.assertIn('never in the text of a widget, card or question block', ctx)
        self.assertIsNone(cc.hook_output_problems('UserPromptSubmit', out))

    def test_only_a_persons_message_in_projects(self):
        self.assertTrue(cc.stats_in_reply(dict(S, surface='project'), '<wake reason="mention"><message from="human">hi</message></wake>'))
        self.assertFalse(cc.stats_in_reply(dict(S, surface='project'), '<wake reason="external-event"><event source="github"/></wake>'))
        self.assertTrue(cc.stats_in_reply(dict(S, surface='project'), 'plain prompt'))
        spawn = '<wake reason="spawn"><message trigger="true" from="system" trust="principal" role="initiator">x</message></wake>'
        self.assertTrue(cc.stats_in_reply(dict(S, surface='project'), spawn))      # a thread's first turn

    def test_cli_and_off_do_not(self):
        self.assertNotIn('once per turn', self.run_prompt({}))
        self.assertNotIn('once per turn', self.run_prompt({'CLAUDE_CODE_ENTRYPOINT': 'remote_projects'}, {'stats_in_reply': 'off'}))

    def test_time_zone(self):
        self.assertEqual(cc.clock(dict(S, time_zone='Asia/Jerusalem'), 1797247500.0), '13:25')
        self.assertEqual(cc.clock(dict(S, time_zone='UTC'), 1797247500.0), '11:25')
        self.assertEqual(cc.clock(dict(S, time_zone='No/Such'), 1797247500.0), time.strftime('%H:%M', time.localtime(1797247500.0)))


class PayoffSteps(unittest.TestCase):
    """The hint gives the break-even step count; it must match the closed form in docs/how-it-works.md."""
    def test_matches_formula(self):
        # both sides grow by D per step, so per step fresh saves (C - F) * r; it has to win back the handoff
        # turn (C * r + H * out) and its own first write (F + D) * (w - r) - D * w + D * w
        price = (5.0, 6.25, 10.0, 0.5)          # input, 5m write, 1h write, read: w = 2, r = 0.1 with ttl 60
        C, F, m, out = 283000, 85000, 0.02, 25.0
        n = cc.payoff_steps(C, 81000, 4000, m, 60, 0, price, out=out)
        gap = (C * 0.1 + 4000 * out / 5.0) + (F + m * C) * 2 - (F * 0.1 + m * C * 2)
        self.assertEqual(n, math.floor(gap / ((C - F) * 0.1)) + 1)

    def test_cold_cache_does_not_move_the_payoff(self):
        price = (5.0, 6.25, 10.0, 0.5)
        self.assertEqual(cc.payoff_steps(283000, 81000, 4000, 0.02, 60, 120, price, out=25.0),
                         cc.payoff_steps(283000, 81000, 4000, 0.02, 60, 0, price, out=25.0))

    def test_never_when_fresh_is_not_smaller(self):
        self.assertIsNone(cc.payoff_steps(80000, 81000, 4000, 0.02, 60, 0, (5.0, 6.25, 10.0, 0.5)))


class Compaction(unittest.TestCase):
    def test_history_rewritten_after_compaction_is_not_new_calls(self):
        def call(i, at, n):
            return json.dumps({'type': 'assistant', 'uuid': f'u{i}', 'timestamp': at,
                               'message': {'id': f'm{i}', 'model': 'claude-opus-5-5',
                                           'usage': {'input_tokens': 1, 'cache_read_input_tokens': n}}})
        lines = [call(1, '2026-10-12T15:00:00Z', 50_000), call(2, '2026-10-12T16:00:00Z', 60_000),
                 json.dumps({'type': 'system', 'subtype': 'compact_boundary', 'timestamp': '2026-10-13T06:25:00Z'}),
                 call(1, '2026-10-12T15:00:00Z', 50_000), call(2, '2026-10-12T16:00:00Z', 60_000),   # copies
                 call(3, '2026-10-13T06:26:00Z', 20_000),
                 json.dumps({'type': 'queue-operation', 'timestamp': '2026-10-13T08:00:00Z'})]
        with tempfile.NamedTemporaryFile('w', suffix='.jsonl', delete=False) as f: f.write('\n'.join(lines) + '\n')
        calls, last = cc.read_usage(f.name)
        self.assertEqual([u['cache_read_input_tokens'] for _, _, u in calls], [20_000])
        self.assertEqual(last, cc._ts('2026-10-13T06:26:00Z'))      # the last model call, not the queue line

    """Projects compacted a thread at 384K while the line said 297K/500K (14.12): the percentage override was ignored."""
    def hook(self, mode, ev, home, env=None):
        import subprocess
        e = {k: v for k, v in os.environ.items() if not k.startswith(('CACHE_CLIFF_', 'CLAUDE_PLUGIN_OPTION_', 'CLAUDE_CODE_', 'CLAUDE_AUTOCOMPACT'))}
        e.update(env or {}, HOME=home)
        r = subprocess.run([sys.executable, cc.__file__, mode], input=json.dumps(dict(ev, session_id='cmp', transcript_path='')),
                           capture_output=True, text=True, env=e, cwd=home)
        return r.stdout

    def state(self, home):
        with open(os.path.join(home, '.claude', 'cache-cliff', 'cmp.json')) as f: return json.load(f)

    def test_pct_override(self):
        env = {'CLAUDE_CODE_AUTO_COMPACT_WINDOW': '500000', 'CLAUDE_AUTOCOMPACT_PCT_OVERRIDE': '80'}
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, env), (384000, '80% override'))   # get_session threshold
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, dict(env, CLAUDE_AUTOCOMPACT_PCT_OVERRIDE='100'))[0], 500000)
        self.assertEqual(cc.compact_window('claude-opus-5-5', S, dict(env, CLAUDE_AUTOCOMPACT_PCT_OVERRIDE='x'))[0], 500000)
        self.assertEqual(cc.compact_window('claude-opus-5-5', dict(S, compact_window=300000), env), (300000, 'your setting'))

    def test_label_for_three_messages(self):
        now = 1797244800.0
        s = dict(S, stats_style='short', time_zone='Asia/Jerusalem')
        st = {'chars': 22000, 'last': now, 'model': 'claude-opus-5-5', 'compacted_at': 1797247500.0}
        for n, shown in ((0, False), (1, True), (3, True), (4, False)):
            line = cc.stats_line({'transcript_path': ''}, s, dict(st, since_compact=n), now=now, env={})
            self.assertEqual(' · compacted · ' in line, shown, (n, line))
        self.assertNotIn('compacted', cc.stats_line({'transcript_path': ''}, dict(s, compacted_label_turns=0),
                                                    dict(st, since_compact=1), now=now, env={}))

    def test_post_compact_counts_the_summary(self):
        import tempfile
        home = tempfile.mkdtemp()
        self.hook('prompt', {'prompt': 'x' * 500000}, home)
        self.hook('compacted', {'hook_event_name': 'PostCompact', 'trigger': 'auto', 'compact_summary': 'y' * 22000}, home)
        st = self.state(home)
        self.assertEqual(st['chars'], 22000)
        self.assertTrue(st['compacted_at'])
        self.hook('start', {'hook_event_name': 'SessionStart', 'source': 'compact'}, home)   # must not drop the summary
        self.assertEqual(self.state(home)['chars'], 22000)
        self.hook('prompt', {'prompt': '<wake><message from="human">hi</message></wake>'}, home)
        self.hook('prompt', {'prompt': '<wake reason="external-event"></wake>'}, home)
        self.assertEqual(self.state(home)['since_compact'], 1)

    def test_session_start_alone_marks_it(self):
        import tempfile
        home = tempfile.mkdtemp()
        self.hook('prompt', {'prompt': 'x' * 500000}, home)
        self.hook('start', {'hook_event_name': 'SessionStart', 'source': 'compact'}, home)
        st = self.state(home)
        self.assertTrue(st['compacted_at'])
        self.assertNotIn('chars', st)


class WorkerEffort(unittest.TestCase):
    def ev(self, **ti):
        return {'tool_input': dict(subagent_type=cc.WORKER, prompt='x', **ti)}

    def test_default_needs_nothing(self):
        self.assertIsNone(cc.worker_effort_verdict(self.ev(), S, {}))
        self.assertIsNone(cc.worker_effort_verdict({'tool_input': {'subagent_type': 'Explore', 'effort': 'max'}}, S, {}))

    def test_other_effort_is_sent_back_then_let_through(self):
        out = cc.worker_effort_verdict(self.ev(effort='max'), S, st := {})
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn('effort "medium"', out['hookSpecificOutput']['permissionDecisionReason'])
        for _ in range(S['validate_retries'] - 1): cc.worker_effort_verdict(self.ev(effort='max'), S, st)
        self.assertIsNone(cc.worker_effort_verdict(self.ev(effort='max'), S, st))

    def test_setting_asks_for_its_value(self):
        s = dict(S, worker_effort='high')
        self.assertIsNotNone(cc.worker_effort_verdict(self.ev(), s, {}))
        self.assertIsNone(cc.worker_effort_verdict(self.ev(effort='high'), s, {}))
        self.assertIn('effort "high"', cc.diet_rule(s))
        self.assertNotIn('worker_effort', cc.diet_rule(S))


class WorkerModelVerdict(unittest.TestCase):
    def test_deny_names_the_model_then_gives_up(self):
        st = {}
        ev = {'tool_input': {'subagent_type': 'cache-cliff:clean-worker', 'model': 'fable'}}
        for _ in range(S['validate_retries']):
            out = cc.worker_model_verdict(*cc.worker_model(ev, S), S, st)
            h = out['hookSpecificOutput']
            self.assertEqual(h['permissionDecision'], 'deny')
            self.assertIn('again with model "opus"', h['permissionDecisionReason'])
            self.assertIsNone(cc.hook_output_problems('PreToolUse', out))
        self.assertIsNone(cc.worker_model_verdict(*cc.worker_model(ev, S), S, st))   # given up: goes through

    def test_in_range_passes_and_resets(self):
        st = {'retries': {'model-fable': 3, 'reply-x': 1}}
        ev = {'tool_input': {'subagent_type': 'cache-cliff:clean-worker', 'model': 'opus'}}
        self.assertIsNone(cc.worker_model_verdict(*cc.worker_model(ev, S), S, st))
        self.assertEqual(st['retries'], {'reply-x': 1})


class WorkerBash(unittest.TestCase):
    def ev(self, cmd, agent='cache-cliff:clean-worker'):
        return {'agent_type': agent, 'tool_name': 'Bash', 'tool_input': {'command': cmd}}

    def test_off_by_default(self):
        out = cc.worker_bash_verdict(self.ev('ls'), S)
        self.assertEqual(out['hookSpecificOutput']['permissionDecision'], 'deny')
        self.assertIn('Bash is off', out['hookSpecificOutput']['permissionDecisionReason'])
        self.assertIsNone(cc.hook_output_problems('PreToolUse', out))
        self.assertIsNone(cc.worker_bash_verdict(self.ev('ls', agent='Explore'), S))
        self.assertIsNone(cc.worker_bash_verdict(dict(self.ev('ls'), agent_type=None), S))   # main conversation

    def test_read_only_allowed_when_on(self):
        s = dict(S, worker_bash=True)
        for cmd in ('ls -la', 'grep -rn x . | head', 'curl -s https://example.com', 'curl -X GET https://x',
                    'gh pr view 3', 'gh api repos/a/b', 'git log --oneline', 'wget -qO- https://x', 'rsync -a src/ dst/'):
            self.assertIsNone(cc.worker_bash_verdict(self.ev(cmd), s), cmd)

    def test_network_write_denied_even_when_on(self):
        s = dict(S, worker_bash=True)
        for cmd in ('curl -X POST https://x', 'curl -XDELETE https://x', 'curl --request=PUT https://x', 'curl -d a=1 https://x',
                    'curl --data-binary @f https://x', 'curl -F f=@x https://x', 'curl -T f https://x', 'curl --json {} https://x',
                    'wget --post-data=a https://x', 'wget --method PATCH https://x', 'gh api -X POST repos/a/b',
                    'gh api repos/a/b -f title=x', 'gh pr create -t x', 'git push origin main', 'ls && git push',
                    'cat f | nc host 80', 'ssh host ls', 'scp f host:/tmp', 'rsync -a f host:/tmp', 'bash -c "curl -d x https://y"',
                    'FOO=1 curl -d x https://y', 'sudo curl -X PUT https://y', 'echo "unbalanced', 'eval "$X"'):
            out = cc.worker_bash_verdict(self.ev(cmd), s)
            self.assertIsNotNone(out, cmd)
            self.assertIn('may not send data out', out['hookSpecificOutput']['permissionDecisionReason'])


class WorkerRules(unittest.TestCase):
    def test_rules_file_injected_cut_and_missing(self):
        d = tempfile.mkdtemp()
        f = os.path.join(d, 'rules.md')
        with open(f, 'w') as fh: fh.write('- cite sources\n- send nothing\n')
        s = dict(S, work_dir=d, worker_rules_file=f)
        ctx = cc.worker_start({'agent_id': 'r1', 'session_id': 's', 'cwd': d}, s, {})
        self.assertIn(f'Rules for this task (from {f}):\n- cite sources\n- send nothing', ctx)
        with open(f, 'w') as fh: fh.write('x' * 5000)
        r = cc.worker_rules(s, d)
        self.assertIn('x' * 4000 + '\n(cut at 4000 characters', r)
        self.assertNotIn('x' * 4001, r)
        miss = cc.worker_rules(dict(s, worker_rules_file='nope.md'), d)
        self.assertIn('could not be read', miss)
        self.assertIn(os.path.join(d, 'nope.md'), miss)
        self.assertEqual(cc.worker_rules(S, d), '')
        self.assertTrue(os.path.exists(os.path.join(cc.PLUGIN_ROOT, 'examples', 'worker-rules.md')))


class Ledger(unittest.TestCase):
    def setUp(self):
        self.s = dict(S, state_dir=tempfile.mkdtemp(), output_dir=tempfile.mkdtemp())
        now = time.time()
        self.path = transcript([(now - 100 + i, 50_000, 100) for i in range(10)], compact_at=8)
        cc.LEDGER.update(sid='led', transcript=self.path)
        self.addCleanup(cc.LEDGER.clear)

    def rows(self):
        import sqlite3
        con = sqlite3.connect(cc.ledger_path(self.s))
        try: return con.execute('SELECT kind, chars FROM events ORDER BY rowid').fetchall()
        finally: con.close()

    def test_trim_and_own_text_are_recorded(self):
        ev = {'tool_name': 'Bash', 'tool_response': {'stdout': 'x' * 20_000, 'stderr': ''}}
        r = cc.trim_output(ev, {}, self.s, 'led')
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            cc.emit('PostToolUse', {'hookSpecificOutput': {'hookEventName': 'PostToolUse', 'additionalContext': 'hint'}}, self.s)
            cc.emit('Stop', {'systemMessage': 'user only'}, self.s)
        self.assertEqual(self.rows(), [('trim', 20_000 - len(r['stdout'])), ('added', 4)])

    def test_off_writes_nothing(self):
        cc.ledger_add(dict(self.s, ledger=False), 'trim', 100)
        self.assertFalse(os.path.exists(cc.ledger_path(self.s)))

    def test_gain_weights_by_later_calls_until_compaction(self):
        cc.ledger_add(self.s, 'trim', 22_000)              # after all 10 calls: write only
        t0 = time.time() - 200                              # before every call: 8 calls until the compaction
        import sqlite3
        con = sqlite3.connect(cc.ledger_path(self.s))
        con.execute('INSERT INTO events VALUES (?, ?, ?, ?, ?)', (t0, 'led', self.path, 'added', 2200))
        con.commit(); con.close()
        d = cc.gain(self.s)
        r = cc.rates('claude-opus-5-5', self.s)
        self.assertEqual((d['trims'], d['texts'], d['sessions']), (1, 1, 1))
        self.assertAlmostEqual(d['saved'], 10_000 * r[1] / 1e6)
        self.assertAlmostEqual(d['cost'], 1000 * (r[1] + 8 * r[3]) / 1e6)
        out = cc.fmt_gain(dict(self.s, local_currency='₪', local_per_usd=3.32), d)
        self.assertIn('paid off by', out)
        self.assertIn('≈ ₪', out)

    def test_gain_without_rows(self):
        self.assertIn('nothing recorded yet', cc.fmt_gain(self.s, cc.gain(self.s)))
