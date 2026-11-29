"""Offline delegated-input regressions. All synthetic fixtures live in work/tmp/."""
import argparse
import contextlib
import datetime as D
import io
import json
from pathlib import Path
import tempfile
import unittest

import extra_stats
import merge
import parse
from test_merge import PRICES

ROOT = Path(__file__).resolve().parent


class DelegatedInputsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=ROOT / 'tmp')
        self.home = Path(self.tmp.name)
        self.p = parse.Parser(self.home, 'test')
        self.t = parse.stamp('2026-03-14T10:00:00+09:00')

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, rows):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
        return path

    def input(self, tool, sid, t=None, mode=None, text='왜 안 돼 씨발 코드 테스트 다시 해', parser=None):
        p = parser or self.p
        t = t or self.t
        s = p.session(tool, sid, '/p/synthetic')
        p.message(s, t)
        p.prompt(s, t, text, tool, input_mode=mode)
        p.usage(s, t + D.timedelta(seconds=1), 'gpt-5', {'input_noncache': 10, 'output': 2})
        return s

    def test_codex_source_originator_subagent_and_mirror_dedup(self):
        modes = [({'source': 'exec'}, True),
                 ({'source': 'cli', 'originator': 'codex_exec'}, True),
                 ({'source': {'subagent': {'thread_spawn': {}}}}, True),
                 ({'source': 'cli'}, False), ({}, False)]
        for i, (meta, _) in enumerate(modes):
            def row(typ, payload, sec=0):
                return {'type': typ, 'timestamp': (self.t + D.timedelta(seconds=sec)).isoformat(), 'payload': payload}
            self.write(f'.codex/sessions/rollout-{i}.jsonl', [
                row('session_meta', meta), row('turn_context', {'model': 'gpt-5'}),
                row('event_msg', {'type': 'user_message', 'message': '설명해줘 코드 테스트'}),
                row('response_item', {'type': 'message', 'role': 'user', 'content': '설명해줘 코드 테스트'}),
                row('event_msg', {'type': 'token_count', 'info': {'last_token_usage': {'input_tokens': 10, 'output_tokens': 2}}}, 1)])
        with contextlib.redirect_stdout(io.StringIO()): self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['delegated_inputs_excluded']['codex'], 3)
        self.assertEqual(out['topics']['prompt_count'], 2)
        self.assertEqual(out['totals']['sessions'], 5)
        self.assertEqual(out['totals']['prompts'], 5)
        self.assertEqual(out['totals']['tokens']['input_noncache'], 50)
        self.assertEqual(out['diagnostics']['codex_prompt_mirror_records_excluded'], 5)
        self.assertTrue(out['validation']['all_passed'])

    def test_late_codex_metadata_also_excludes_early_input(self):
        self.write('.codex/sessions/rollout-late.jsonl', [
            {'timestamp': self.t.isoformat(), 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '설명해줘'}},
            {'timestamp': self.t.isoformat(), 'type': 'session_meta', 'payload': {'source': 'exec'}}])
        with contextlib.redirect_stdout(io.StringIO()): self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['delegated_inputs_excluded']['codex'], 1)
        self.assertEqual(out['topics']['prompt_count'], 0)

    def test_claude_sdk_print_sidechain_and_history_mirrors(self):
        flags = [{'entrypoint': v} for v in ('sdk-cli', 'sdk-ts', 'sdk-py', 'sdk', 'print')]
        flags += [{'promptSource': 'sdk'}, {'turnOrigin': 'sdk'}, {'isSidechain': True}, {'entrypoint': 'cli'}]
        history = []
        for i, flag in enumerate(flags):
            text = f'코드 테스트 설명해줘 {i}'
            r = {'timestamp': self.t.isoformat(), 'sessionId': str(i), 'cwd': '/p/synthetic', 'uuid': str(i)}
            self.write(f'.claude/projects/a/{i}.jsonl', [dict(r, type='user', message={'content': text}, **flag),
                dict(r, uuid=f'a{i}', type='assistant', message={'id': f'a{i}', 'model': 'claude-test', 'usage': {'input_tokens': 10}})])
            history.append({'timestamp': self.t.isoformat(), 'sessionId': str(i), 'display': text})
        self.write('.claude/history.jsonl', history)
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.parse_claude(); self.p.parse_history('claude')
        out = self.p.finalize()
        self.assertEqual(out['delegated_inputs_excluded']['claude'], 8)
        self.assertEqual(out['history_inputs']['claude']['delegated_history_excluded'], 8)
        self.assertEqual(out['topics']['prompt_count'], 1)
        self.assertEqual(out['totals']['sessions'], 9)
        self.assertEqual(out['totals']['tokens']['input_noncache'], 90)

    def test_claude_explicit_human_sources_are_protected_from_burst_rule(self):
        for source in ('typed', 'queued'):
            self.assertEqual(parse.claude_input_mode({'promptSource': source}), 'interactive')
            self.assertEqual(parse.claude_input_mode({'entrypoint': 'sdk-cli', 'promptSource': source}), 'delegated')
        self.assertIsNone(parse.claude_input_mode({}))

    def test_grok_headless_metadata_below_burst_threshold(self):
        for i, kind in enumerate(('headless', 'interactive', None)):
            path = self.home / f'.grok/sessions/{i}/summary.json'
            path.parent.mkdir(parents=True)
            summary = {'info': {'id': str(i)}, 'current_model_id': 'grok-test'}
            if kind: summary['session_kind'] = kind
            path.write_text(json.dumps(summary))
            self.write(f'.grok/sessions/{i}/updates.jsonl', [
                {'timestamp': self.t.isoformat(), 'params': {'update': {'sessionUpdate': 'user_message_chunk', 'content': {'text': '왜 안 돼 설명해줘'}}}},
                {'timestamp': (self.t + D.timedelta(seconds=1)).isoformat(), 'params': {'update': {'sessionUpdate': 'turn_completed', 'usage': {'inputTokens': 10, 'outputTokens': 2}}}}])
        self.p.parse_grok()
        out = self.p.finalize()
        self.assertEqual(out['delegated_inputs_excluded']['grok'], 1)
        self.assertEqual(out['topics']['prompt_count'], 2)
        self.assertEqual(out['totals']['tokens']['input_noncache'], 30)

    def test_agy_unknown_source_burst_end_to_end(self):
        for i in range(20):
            t = self.t + D.timedelta(seconds=i * 120)
            self.write(f'.gemini/antigravity-cli/brain/{i}/.system_generated/logs/transcript.jsonl', [
                {'type': 'USER_INPUT', 'source': 'USER_EXPLICIT', 'step_index': 0, 'created_at': t.isoformat(), 'content': '왜 안 돼 코드 테스트'},
                {'type': 'PLANNER_RESPONSE', 'source': 'MODEL', 'step_index': 1, 'created_at': (t + D.timedelta(seconds=1)).isoformat(), 'model': 'gemini-test', 'input_tokens': 10}])
        self.p.parse_agy()
        out = self.p.finalize()
        self.assertEqual(out['delegated_inputs_excluded']['agy'], 20)
        self.assertEqual(out['delegated_input_reasons']['agy'], {'singleton_burst': 20})
        self.assertEqual(out['totals']['sessions'], 20)
        self.assertEqual(out['totals']['tokens']['input_noncache'], 200)
        self.assertEqual(out['topics']['prompt_count'], 0)
        self.assertTrue(out['validation']['all_passed'])

    def test_burst_applies_to_all_tools_without_metadata(self):
        for tool in ('claude', 'codex', 'agy', 'grok', 'goose'):
            for i in range(20): self.input(tool, str(i), self.t + D.timedelta(seconds=i))
        out = self.p.finalize()
        self.assertEqual(out['delegated_inputs_excluded'], dict.fromkeys(('claude', 'codex', 'agy', 'grok', 'goose'), 20))
        self.assertEqual(out['topics']['prompt_count'], 0)
        self.assertEqual(out['totals']['sessions'], 100)

    def test_sliding_window_inclusive_hour_and_not_clock_hour(self):
        for i in range(19): self.input('grok', str(i), self.t + D.timedelta(seconds=i))
        self.input('grok', 'last', self.t + D.timedelta(seconds=3600))
        self.assertEqual(self.p.finalize()['delegated_inputs_excluded']['grok'], 20)

    def test_just_outside_hour_not_excluded(self):
        for i in range(19): self.input('grok', str(i), self.t)
        self.input('grok', 'last', self.t + D.timedelta(seconds=3601))
        self.assertEqual(self.p.finalize()['topics']['prompt_count'], 20)

    def test_under_threshold_multi_input_and_explicit_ui_are_retained(self):
        for i in range(19): self.input('agy', str(i))
        self.input('agy', 'two'); self.input('agy', 'two')
        for i in range(25): self.input('grok', f'ui{i}', mode='interactive')
        out = self.p.finalize()
        self.assertEqual(out['topics']['prompt_count'], 46)
        self.assertEqual(sum(out['delegated_inputs_excluded'].values()), 0)

    def test_no_cross_tool_or_korean_midnight_grouping(self):
        midnight = parse.stamp('2026-03-15T00:00:00+09:00')
        for i in range(19):
            self.input('grok', f'before{i}', midnight - D.timedelta(seconds=1))
            self.input('grok', f'after{i}', midnight)
            self.input('agy', str(i), midnight)
        self.assertEqual(self.p.finalize()['topics']['prompt_count'], 57)

    def test_known_delegated_sidechain_inputs_do_not_hide_unknown_singletons(self):
        for i in range(20):
            self.input('claude', str(i))
            self.input('claude', str(i), mode='delegated')
        out = self.p.finalize()
        self.assertEqual(out['topics']['prompt_count'], 0)
        self.assertEqual(out['delegated_input_reasons']['claude'], {'metadata': 20, 'singleton_burst': 20})
        self.assertEqual(out['totals']['prompts'], 40)

    def test_metadata_batch_does_not_supply_unknown_burst_threshold(self):
        for i in range(30): self.input('grok', f'd{i}', mode='delegated')
        for i in range(19): self.input('grok', f'u{i}')
        out = self.p.finalize()
        self.assertEqual(out['topics']['prompt_count'], 19)
        self.assertEqual(out['delegated_inputs_excluded']['grok'], 30)

    def test_all_human_metrics_match_clean_inputs_usage_and_cost_preserved(self):
        clean = parse.Parser(self.home, 'test')
        all_human = parse.Parser(self.home, 'test')
        human_t = self.t - D.timedelta(days=1)
        for p in (self.p, clean, all_human):
            self.input('claude', 'human', human_t, 'interactive', '디자인 버튼을 설명해줘', p)
        for i in range(20):
            self.input('grok', str(i), parser=self.p)
            self.input('grok', str(i), mode='interactive', parser=all_human)
        out, baseline, unfiltered = self.p.finalize(), clean.finalize(), all_human.finalize()
        for k in ('habits', 'topics', 'emotions', 'extra', 'human_prompts_daily', 'prompt_weekday_hour', 'intent_groups', 'sensitive_words', 'prompts_by_tool_month'):
            if k == 'prompts_by_tool_month':
                for month, row in out[k]['monthly'].items():
                    expected = baseline[k]['monthly'][month]
                    self.assertEqual(row['total'], expected['total'])
                    self.assertEqual(row['top_tools'], expected['top_tools'])
                    self.assertEqual({x: v for x, v in row['by_tool'].items() if v},
                                     {x: v for x, v in expected['by_tool'].items() if v})
            elif k == 'extra':
                # Project usage cards still include delegated sessions.
                self.assertEqual({x: v for x, v in out[k].items() if x != 'one_day_projects_by_month'},
                                 {x: v for x, v in baseline[k].items() if x != 'one_day_projects_by_month'}, k)
            else:
                self.assertEqual(out[k], baseline[k], k)
        self.assertEqual(out['totals'], unfiltered['totals'])
        self.assertEqual(out['daily'], unfiltered['daily'])
        a = merge.merge({'test': out}, PRICES)
        b = merge.merge({'test': unfiltered}, PRICES)
        self.assertEqual(a['totals'], b['totals'])
        self.assertEqual(a['costs'], b['costs'])
        self.assertEqual(a['delegated_inputs_excluded']['grok'], 20)
        self.assertEqual(a['delegated_input_missing_devices'], [])
        self.assertEqual(self.p.pending_habits, [])

    def test_anger_rank_29_excluded_30_included_and_recomputed_after_merge(self):
        a = extra_stats.empty_anger()
        a['by_model'] = {'small': {'prompt_count': 29, 'anger_count': 29},
                         'large': {'prompt_count': 30, 'anger_count': 1},
                         'unknown(grok)': {'prompt_count': 100, 'anger_count': 100}}
        extra_stats.finish_anger(a)
        self.assertEqual([r['model'] for r in a['most_scolded_top_5']], ['large'])
        devices = {}
        for d in ('a', 'b'):
            p = parse.Parser(self.home, d)
            for i in range(15): self.input('grok', d, self.t + D.timedelta(seconds=i*2), 'interactive', parser=p)
            devices[d] = p.finalize()
            self.assertEqual(devices[d]['extra']['anger']['most_scolded_top_5'], [])
        merged = merge.merge(devices, PRICES)
        self.assertEqual(merged['anger']['most_scolded_top_5'][0]['prompt_count'], 30)
        devices['b'].pop('human_input_selection_version')
        old = merge.merge(devices, PRICES)
        self.assertEqual(old['delegated_input_missing_devices'], ['b'])
        self.assertTrue(any('delegated input filtering missing' in warning for warning in old['uncertainties']))


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--exclusions', required=True, type=Path)
    args = ap.parse_args()
    parse.load_exclusions([], args.exclusions)
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(n)
        for n in ('test_parse', 'test_merge', 'test_task7', 'test_task8', 'test_task9'))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(not result.wasSuccessful())
