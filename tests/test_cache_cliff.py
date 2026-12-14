"""Offline tests. Run: python3 -m unittest discover -s tests"""
import json, os, sys, tempfile, time, unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'scripts'))
import cache_cliff as cc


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


class Formula(unittest.TestCase):
    P = cc.PRICES['claude-opus-5-5']

    def test_small_context_stays(self):
        stay, fresh = cc.costs(80_000, 30_000, 4000, 10, 0.021, 60, 1, self.P)
        self.assertLess(stay, fresh)

    def test_big_context_moves(self):
        stay, fresh = cc.costs(400_000, 30_000, 4000, 10, 0.021, 60, 1, self.P)
        self.assertGreater(stay, fresh)

    def test_cold_cache_moves_earlier(self):
        warm = cc.costs(80_000, 30_000, 4000, 10, 0.021, 60, 1, self.P)
        cold = cc.costs(80_000, 30_000, 4000, 10, 0.021, 60, 90, self.P)
        self.assertGreater(cold[0], warm[0])
        self.assertGreater(cold[0], cold[1])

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

    def test_detects_projects(self):
        self.assertEqual(cc.surface(S, self.ENV), 'project')
        self.assertEqual(cc.surface(S, {}), 'cli')
        self.assertEqual(cc.surface(dict(S, surface='project'), {}), 'project')

    def test_estimates_without_transcript_and_says_new_thread(self):
        now = time.time()
        st = {'chars': 900_000, 'prev_last': now - 60}     # ~300k tokens counted by the tool/stop hooks
        msg, line = cc.decide({'transcript_path': '', 'session_id': 'p'}, S, now=now, state=st, env=self.ENV)
        self.assertIn('project est', line)
        self.assertIn('C=360000', line)
        self.assertIsNotNone(msg)
        self.assertIn('new thread', msg)
        self.assertNotIn('/compact', msg)
        self.assertIn('estimated', msg)

    def test_quiet_when_small(self):
        st = {'chars': 30_000}
        self.assertIsNone(cc.decide({'session_id': 'q'}, S, state=st, env=self.ENV)[0])

    def test_cli_message_keeps_compact(self):
        now = time.time()
        path = transcript([(now - 100 + i, 30_000 + i * 25_000, 1000) for i in range(14)])
        msg = cc.decide({'transcript_path': path, 'session_id': 'r'}, S, now=now, state={}, env={})[0]
        self.assertIn('/compact', msg)


class OutputDiet(unittest.TestCase):
    def test_rule_uses_settings(self):
        r = cc.diet_rule(dict(S, long_output_chars=1500, search_tool='fastgrep'))
        self.assertIn('1500 characters', r)
        self.assertIn('fastgrep', r)

    def test_custom_rule(self):
        self.assertEqual(cc.diet_rule(dict(S, diet_rule='Files over {long}.')), 'Files over 3000.')

    def test_nudge_big_output_once_then_rate_limited(self):
        st = {'chars': 50_000}
        ev = {'tool_name': 'Bash'}
        self.assertIsNone(cc.diet_nudge(ev, st, S, 5_000))
        self.assertIn('~50k', cc.diet_nudge(ev, st, S, 50_000))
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
    B64 = 'iVBORw0KGgo' + 'A' * 444_000

    def test_image_counts_as_fixed(self):
        self.assertEqual(cc.size({'type': 'image', 'source': {'data': self.B64}}), 5000)
        self.assertEqual(cc.size([{'type': 'text', 'text': 'hi'}, {'type': 'image', 'file': {'base64': self.B64}}]),
                         len('type') + len('text') + len('text') + 2 + 5000)

    def test_bare_base64_counts_as_fixed(self):
        self.assertEqual(cc.size(self.B64), 5000)
        self.assertEqual(cc.size({'file': {'base64': self.B64, 'type': 'image/png'}}, 3000), len('file') + 3000)

    @staticmethod
    def png(w, h):
        import base64, struct
        head = b'\x89PNG\r\n\x1a\n' + struct.pack('>I', 13) + b'IHDR' + struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)
        return base64.b64encode(head + b'\0' * 6000).decode()

    def test_png_tokens_from_pixel_size(self):
        self.assertEqual(cc.image_tokens(self.png(200, 200)), 54)          # 200*200/750
        self.assertEqual(cc.image_tokens(self.png(1024, 1024)), 1399)      # within limits: 1024*1024/750
        self.assertLessEqual(cc.image_tokens(self.png(4000, 3000)), 1534)  # downscaled to ~1.15 MP
        self.assertEqual(cc.size({'type': 'image', 'file': {'base64': self.png(200, 200)}}), 162)

    def test_text_still_counts(self):
        text = 'line of log output\n' * 5000
        self.assertEqual(cc.size(text), len(text))

    def test_screenshot_read_does_not_nudge(self):
        ev = {'tool_name': 'Read'}
        self.assertIsNone(cc.diet_nudge(ev, {'chars': 0}, S, cc.size({'type': 'image', 'file': {'base64': self.B64}})))


class Settings(unittest.TestCase):
    def test_env_and_plugin_options(self):
        s = cc.load_settings({'CLAUDE_PLUGIN_OPTION_STEPS_AHEAD': '25', 'CACHE_CLIFF_SHOW_TO': 'user',
                              'CLAUDE_PROJECT_DIR': '/nonexistent'})
        self.assertEqual(s['steps_ahead'], 25)
        self.assertEqual(s['show_to'], 'user')


if __name__ == '__main__':
    unittest.main()
