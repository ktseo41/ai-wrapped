"""Task 7 regressions; synthetic fixtures only, offline, work-local writes."""
import argparse
import copy
import hashlib
import json
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest import mock

import claude_backfill as cb
import extra_stats
import merge
import parse
from output_privacy import excluded_names_absent

ROOT = Path(__file__).resolve().parent
PERIOD = {'start': '2026-01-01', 'end_exclusive': '2026-11-30'}


def usage(n=10):
    return {'tokens': {'input_noncache': n, 'output': 2, 'cache_write': 3,
                       'cache_read': 100, 'reasoning': 1}}


def detailed(day, models=None):
    return {'date': day, 'tokens': models or {'claude-test': 115},
            'input_tokens': 10, 'output_tokens': 2, 'cache_write_tokens': 3,
            'cache_read_tokens': 100, 'cost_usd': .2, 'messages': 2, 'sessions': 1}


class Task7Tests(unittest.TestCase):
    def test_intent_requested_examples_and_action_priority(self):
        examples = {
            '진행해': ['응 진행', '다음 진행', '계속 진행', '진행 좋아', '재개', '계속해',
                      '좋아 진행해', '고고', 'ㄱㄱ', 'go', '시작해', '진행해 줘',
                      '계속 해줘', '진행해주세요', '응 진행해줘요'],
            '좋아': ['좋아', '응', '네', '오케이', 'ㅇㅋ', '그래', '그렇게 하자', 'ㅇㅇ', '굿', '응 좋아'],
            '진행상황?': ['진행상황은?', '진행중?', '어디까지', '됐어?', '끝났어?', '진행 상황은?'],
            '커밋': ['커밋', '커밋 푸시', '커밋 푸시 배포', '응 커밋', '좋아 커밋해줘'],
            '한글로': ['한글로', '한글로 답', '한글로 답해', '한국어로 답해줘'],
        }
        for group, variants in examples.items():
            for text in variants:
                with self.subTest(text=text):
                    self.assertEqual(extra_stats.intent_group(text), group)

    def test_intent_rejects_negation_context_unsafe_and_long_prompts(self):
        for text in ['안 진행해', '진행하지 마', '진행해도 돼?', '좋아하지 않아',
                     '다음 오류를 설명해', 'goose', '/go', '네트워크',
                     '진행하는 방법이 궁금한데 설명해 줘요', 'https://example.org/go']:
            self.assertIsNone(extra_stats.intent_group(text), text)
        self.assertIsNone(extra_stats.intent_group(' ' * 20 + '진행'))
        self.assertIsNone(extra_stats.intent_group('배포'))

    def test_intent_counts_original_variants_and_single_character(self):
        p = parse.Parser(ROOT / 'tmp' / 'nonexistent', 'synthetic')
        s = p.session('codex', 'intent', '/p/sample', 'interactive')
        t = parse.stamp('2026-08-03T01:00:00Z')
        for text in ['응 진행', '응 진행', '다음 진행', '진행 좋아', '응', '네']:
            p.message(s, t)
            p.prompt(s, t, text, 'codex_interactive')
        out = p.finalize()
        groups = {r['name']: r for r in out['intent_groups']}
        self.assertEqual(groups['진행해'], {'name': '진행해', 'count': 4, 'variant_count': 3, 'phrase': '응 진행'})
        self.assertEqual(groups['좋아']['count'], 2)
        self.assertEqual(groups['좋아']['variant_count'], 2)
        self.assertTrue(out['validation']['all_passed'])
        self.assertTrue(all(len(k) == 64 for variants in out['extra']['intent_counts_by_hash'].values() for k in variants))

    def test_private_prompt_is_absent_even_from_hash_candidates(self):
        p = parse.Parser(ROOT / 'tmp' / 'nonexistent', 'synthetic', {'secret-folder'})
        s = p.session('codex', 'private', '/p/safe', 'interactive')
        t = parse.stamp('2026-08-03T01:00:00Z')
        for _ in range(4):
            p.message(s, t)
            p.prompt(s, t, 'secret-folder 진행', 'codex_interactive')
        out = p.finalize()
        self.assertTrue(excluded_names_absent(out, {'secret-folder'}))
        for key in ('phrase_counts_by_hash', 'phrase_group_counts_by_hash', 'intent_counts_by_hash'):
            self.assertEqual(out['extra'][key], {})
        self.assertEqual(out['extra']['anger']['prompt_count'], 4)

    def test_selected_reader_does_not_decode_private_values_or_other_providers(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as folder:
            path = Path(folder) / 'hydrated.json'
            path.write_text('{"user_id":{"DO_NOT_DECODE":"PRIVATE_VALUE"}, "providers":{'
                            '"codex":["ALSO_SKIP"],"claude":[{"date":"2026-06-10",'
                            '"total_tokens":100,"user_id":"NESTED_SKIP"}]}}')
            real_loads = json.loads
            with mock.patch.object(cb.json, 'loads', wraps=real_loads) as decode:
                out = cb.read_selected(path, ('providers', 'claude'))
            decoded_inputs = [args.args[0] for args in decode.call_args_list]
            self.assertFalse(any(secret in value for value in decoded_inputs
                                 for secret in ('DO_NOT_DECODE', 'PRIVATE_VALUE', 'ALSO_SKIP', 'NESTED_SKIP')))
            self.assertEqual(out, [{'date': '2026-06-10', 'total_tokens': 100}])

    def test_backfill_precedence_components_unknown_basis_and_no_partial_topup(self):
        months = {'2026-07': {'daily': [detailed('2026-07-01'), detailed('2026-07-02')],
                  'model_usage': {'claude-test': {'input_tokens': 20, 'output_tokens': 4,
                         'cache_write': 6, 'cache_read': 200, 'cost_usd': .4}}}}
        hydrated = [{'date': d, 'total_tokens': 999, 'messages': 1} for d in
                    ('2026-06-30', '2026-07-01', '2026-07-02', '2026-07-03')]
        daily = {'2026-07-02': {'claude': usage()}, '2026-07-03': {'codex': usage()}}
        original = copy.deepcopy((months, hydrated, daily))
        block = cb.build_backfill(months, hydrated, daily, {}, PERIOD)
        self.assertEqual(set(block['daily']), {'2026-06-30', '2026-07-01', '2026-07-03'})
        self.assertEqual(block['daily']['2026-07-01']['headline_tokens'], 15)
        self.assertEqual(block['daily']['2026-07-01']['raw_total_tokens'], 115)
        self.assertIsNone(block['daily']['2026-06-30']['headline_tokens'])
        self.assertEqual(block['known_headline_tokens_added'], 15)
        self.assertEqual(block['unconverted_raw_tokens_added'], 1998)
        self.assertEqual(block['monthly_model_usage']['2026-07']['claude-test']['missing_log_days_tokens_including_cache_read'], 115)
        self.assertEqual((months, hydrated, daily), original)

    def test_zero_token_log_day_still_prevents_daywide_topup(self):
        log = usage(0)
        log['tokens'] = dict.fromkeys(log['tokens'], 0)
        out = cb.build_backfill({}, [{'date': '2026-07-01', 'total_tokens': 999}],
                                {'2026-07-01': {'claude': log}}, {}, PERIOD)
        self.assertEqual(out['daily'], {})

    def test_backfill_validation_detects_mixed_units_and_component_drift(self):
        block = cb.build_backfill({'2026-07': {'daily': [detailed('2026-07-01')],
                                   'model_usage': {}}},
                                  [{'date': '2026-07-02', 'total_tokens': 999}], {}, {}, PERIOD)
        self.assertTrue(all(cb.backfill_checks(block, {}).values()))
        broken = copy.deepcopy(block)
        broken['daily']['2026-07-02']['headline_tokens'] = 999
        checks = cb.backfill_checks(broken, {})
        self.assertFalse(checks['claude_backfill_unknown_headline_not_invented'])
        self.assertFalse(checks['claude_backfill_separate_totals'])
        broken = copy.deepcopy(block)
        broken['daily']['2026-07-01']['components']['cache_read'] += 1
        self.assertFalse(cb.backfill_checks(broken, {})['claude_backfill_headline_components'])

    def test_three_scenarios_actual_days_streak_ranges_tie_and_history_dedup(self):
        logs = {'2026-07-01': {'claude': usage()}, '2026-07-03': {'codex': usage()}}
        supplement = {d: {'raw_total_tokens': 100} for d in ('2026-07-01', '2026-07-02')}
        out = cb.usage_scenarios(logs, supplement,
                                {'2026-07-02': 5, '2026-07-04': 1}, '2026-07-04')
        self.assertEqual([v['usage_days'] for v in out.values()], [2, 3, 4])
        self.assertEqual([v['longest_days'] for v in out.values()], [1, 3, 4])
        self.assertEqual(out['token_records_only']['longest_start'], '2026-07-01')
        self.assertEqual(out['with_monitor_and_history']['longest_end'], '2026-07-04')
        self.assertEqual(out['with_monitor_and_history']['current_days'], 4)

    def test_model_adoption_day_and_month_precision_and_no_invented_day(self):
        months = {'2026-08': {'daily': [detailed('2026-08-27', {'claude-fable-5': 115})],
                   'model_usage': {'claude-fable-5': {'input_tokens': 1},
                                   'claude-month-only': {'output_tokens': 7}}}}
        block = cb.build_backfill(months, [], {}, {}, PERIOD)
        records = cb.adoption_records({'claude-fable-5': '2026-11-01'}, block['model_first_observed'])
        self.assertEqual(records['claude-fable-5']['value'], '2026-08-27')
        self.assertEqual(records['claude-fable-5']['precision'], 'day')
        self.assertEqual(records['claude-month-only']['value'], '2026-08')
        self.assertEqual(records['claude-month-only']['precision'], 'month')
        exact = cb.adoption_records({'claude-month-only': '2026-08-18'},
                                   block['model_first_observed'])
        self.assertEqual(exact['claude-month-only']['value'], '2026-08-18')

    def test_adoption_artifact_release_delay_and_unknown_release(self):
        from update_adoption import update_adoption
        old = {'claude-test': {'release': '2026-08-01', 'first_use': '2026-11-01', 'days': 92}}
        observed = {'claude-test': {'value': '2026-08-27', 'precision': 'day', 'source': 'monitor_cache_daily'},
                    'claude-month': {'value': '2026-08', 'precision': 'month', 'source': 'monitor_cache_monthly'}}
        updated = update_adoption(old, observed)
        self.assertEqual(updated['claude-test']['days'], 26)
        self.assertIsNone(updated['claude-month']['release'])
        self.assertIsNone(updated['claude-month']['days'])
        self.assertEqual(updated['claude-month']['first_use_label'], '2026년 8월 중')
        self.assertEqual(old['claude-test']['first_use'], '2026-11-01')

    def test_one_day_counts_no_named_list_and_month_boundary(self):
        projects = {'alpha': {'activity_dates': ['2026-06-30'], 'tokens': {}},
                    'beta': {'activity_dates': ['2026-07-01'], 'tokens': {}},
                    'gamma': {'activity_dates': ['2026-06-30', '2026-07-01'], 'tokens': {}}}
        out = extra_stats.project_session_cards([], projects)
        self.assertEqual(out['one_day_projects_by_month']['2026-06'], 1)
        self.assertEqual(out['one_day_projects_by_month']['2026-07'], 1)
        self.assertEqual(sum(out['one_day_projects_by_month'].values()), 2)
        self.assertNotIn('one_day_project_list', out)
        self.assertEqual(len(out['one_day_projects_by_month']), 11)

    def test_privacy_whole_json_keys_paths_snippets_escaped_names_and_hashes(self):
        name = 'secret-folder'
        for value in [name, 'SECRET_FOLDER', 's e c r e t f o l d e r',
                      '/private/' + name + '/source', 'secret%2Dfolder', r'secret\u002dfolder',
                      'ｓｅｃｒｅｔ－ｆｏｌｄｅｒ', hashlib.sha256(name.encode()).hexdigest(),
                      hashlib.sha256(name.encode()).hexdigest()[:24]]:
            for tree in ({'snippet': value}, {value: 1}, {'hashes': [value]}):
                self.assertIs(excluded_names_absent(tree, {name}), False)
        self.assertIs(excluded_names_absent({'safe': ['ordinary text', 123]}, {name}), True)

    def test_future_merge_cli_refuses_snippet_leak_without_replacing_output(self):
        from test_merge import fixture
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as folder:
            root = Path(folder)
            data = fixture()
            data['extra']['sensitive_first_last'] = {'first': 'SECRET_FOLDER'}
            source, exclusions, output = (root / name for name in ('input.json', 'exclusions.txt', 'out.json'))
            source.write_text(json.dumps({'mac': data}))
            exclusions.write_text('secret-folder\n')
            output.write_text('previous artifact')
            run = subprocess.run([sys.executable, str(ROOT / 'merge.py'), str(source),
                                  '--exclusions', str(exclusions), '--out', str(output)],
                                 text=True, capture_output=True)
            self.assertEqual(run.returncode, 1)
            self.assertIn('excluded_names_absent', run.stderr)
            self.assertNotIn('secret-folder', run.stdout + run.stderr)
            self.assertNotIn('SECRET_FOLDER', run.stdout + run.stderr)
            self.assertEqual(output.read_text(), 'previous artifact')

    def test_merge_intents_global_variants_representative_and_missing_device(self):
        from test_merge import MergeTests, fixture, PRICES
        helper = MergeTests()
        a = helper.classified('mac', 'a', '응 진행')
        b = helper.classified('wsl', 'b', '다음 진행')
        old = fixture('windows', sid='old')
        old['extra'].pop('intent_counts_by_hash')
        out = merge.merge({'mac': a, 'wsl': b, 'windows': old}, PRICES)
        self.assertEqual(out['intent_groups'][0]['count'], 2)
        self.assertEqual(out['intent_groups'][0]['variant_count'], 2)
        self.assertEqual(out['extra']['intent_missing_devices'], ['windows'])
        self.assertTrue(out['validation']['all_passed'])

    def test_merge_monitor_dedup_and_global_log_precedence(self):
        from test_merge import fixture, PRICES
        a = fixture('mac')
        monitor = cb.build_backfill({}, [{'date': '2026-01-02', 'total_tokens': 5},
                                        {'date': '2026-06-10', 'total_tokens': 20}], {}, {}, PERIOD)
        a['claude_backfill'] = monitor
        b = fixture('wsl', sid='claude-log', model='claude-test')
        b['claude_backfill'] = copy.deepcopy(monitor)
        # Change the synthetic source tool consistently, without changing tokens.
        b['sessions'][0]['tool'] = 'claude'
        b['tools']['claude'] = b['tools'].pop('codex')
        b['daily']['2026-01-02']['claude'] = b['daily']['2026-01-02'].pop('codex')
        out = merge.merge({'mac': a, 'wsl': b}, PRICES)
        self.assertEqual(set(out['claude_backfill']['daily']), {'2026-06-10'})
        self.assertEqual(out['claude_backfill']['unconverted_raw_tokens_added'], 20)
        self.assertTrue(out['validation']['all_passed'])


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--exclusions', required=True, type=Path)
    args = ap.parse_args()
    # Validate the operational exclusion file without embedding its names into
    # fixtures, assertion messages, or report text.
    assert parse.load_exclusions([], args.exclusions), 'exclusions file has no project names'
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(name)
                               for name in ('test_parse', 'test_merge', 'test_task7'))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(not result.wasSuccessful())
