"""Offline period/Claude statistics regressions; all fixtures stay in work/."""
import argparse
import copy
import json
from pathlib import Path
import tempfile
import unittest

import claude_backfill as cb
import claude_stats_cache as sc
import coverage_compare as cc
import merge
import parse
from test_task7 import detailed, usage, PERIOD
from test_merge import fixture, PRICES

ROOT = Path(__file__).resolve().parent


def cache_fixture():
    return {'version': 4, 'lastComputedDate': '2026-08-01',
        'dailyModelTokens': [
            {'date': '2026-01-14', 'tokensByModel': {'claude-test': 10}},
            {'date': '2026-07-14', 'tokensByModel': {'claude-test': 30}}],
        'dailyActivity': [{'date': '2026-01-14', 'messageCount': 99, 'sessionCount': 2}],
        'modelUsage': {'claude-test': {'inputTokens': 10, 'outputTokens': 30,
            'cacheCreationInputTokens': 80, 'cacheReadInputTokens': 1000}}}


def data_fixture():
    return {'period': PERIOD, 'tools': {'claude': {}, 'codex': {}, 'agy': {}, 'grok': {}, 'goose': {}},
        'daily': {'2026-02-10': {'codex': usage()},
                  '2026-07-14': {'claude': usage()},
                  '2026-10-10': {'agy': usage(), 'codex': usage(), 'claude': usage()},
                  '2026-11-10': {'grok': usage(), 'codex': usage(), 'claude': usage()}},
        'human_prompts_daily': {'2026-01-15': {'claude': 3},
            '2026-02-10': {'codex': 2}, '2026-07-14': {'claude': 1},
            '2026-10-10': {'claude': 2, 'codex': 2}},
        'claude_backfill': {'daily': {}}}


class StatsCacheTests(unittest.TestCase):
    def test_numeric_allowlist_never_retains_session_identifiers(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            home = Path(directory)
            (home / '.claude').mkdir()
            source = cache_fixture() | {'longestSession': {'sessionId': 'sensitive-id'},
                                        'user_id': 'private-user'}
            path = home / '.claude/stats-cache.json'
            path.write_text(json.dumps(source))
            before = path.read_bytes(), path.stat().st_mtime_ns
            selected = sc.read_stats_cache(home)
            self.assertNotIn('sensitive-id', json.dumps(selected))
            self.assertNotIn('private-user', json.dumps(selected))
            self.assertEqual(before, (path.read_bytes(), path.stat().st_mtime_ns))

    def test_exact_cumulative_identity_verifies_io_not_cache(self):
        out = sc.build_stats_evidence(cache_fixture(), {}, PERIOD)
        self.assertTrue(out['daily_token_basis_verified'])
        self.assertEqual(out['model_usage']['claude-test']['headline_to_daily_raw_ratio'], 3)
        day = out['daily']['2026-01-14']
        self.assertIsNone(day['headline_tokens'])
        self.assertEqual(day['ratio_converted_headline_tokens'], 30)
        self.assertTrue(day['conversion_estimated'])
        self.assertEqual(out['model_first_observed']['claude-test']['value'], '2026-01-14')

    def test_mismatched_cumulative_basis_prevents_conversion(self):
        cache = cache_fixture()
        cache['modelUsage']['claude-test']['inputTokens'] += 1
        out = sc.build_stats_evidence(cache, {}, PERIOD)
        self.assertFalse(out['daily_token_basis_verified'])
        self.assertIsNone(out['daily']['2026-01-14']['ratio_converted_headline_tokens'])
        self.assertFalse(out['daily']['2026-01-14']['conversion_estimated'])

    def test_missing_model_cannot_be_verified_as_zero(self):
        cache = cache_fixture()
        cache['modelUsage'] = {}
        out = sc.build_stats_evidence(cache, {}, PERIOD)
        self.assertFalse(out['daily_token_basis_verified'])

    def test_overlap_retains_three_unit_comparisons(self):
        logs = {'2026-07-14': {'claude': usage()}}
        out = sc.build_stats_evidence(cache_fixture(), logs, PERIOD)
        row = out['overlap_comparison'][0]
        self.assertEqual((row['stats_raw_tokens'], row['log_input_plus_output'],
                          row['log_headline_tokens'], row['log_including_cache_read']), (30, 12, 15, 115))
        self.assertFalse(row['equals_log_input_plus_output'])

    def test_no_activity_message_count_becomes_human_prompt_count(self):
        out = sc.build_stats_evidence(cache_fixture(), {}, PERIOD)
        self.assertEqual(out['daily_activity_dates'], ['2026-01-14'])
        self.assertNotIn('human_prompts', out)

    def test_date_priority_log_including_zero_then_stats_then_monitor(self):
        logs = {'2026-07-14': {'claude': usage(-5)}}
        evidence = sc.build_stats_evidence(cache_fixture(), logs, PERIOD)
        months = {'2026-01': {'daily': [detailed('2026-01-14')], 'model_usage': {}}}
        out = cb.build_backfill(months, [{'date': '2026-01-14', 'total_tokens': 99},
            {'date': '2026-06-10', 'total_tokens': 100}], logs, {}, PERIOD, evidence)
        self.assertEqual(out['daily']['2026-01-14']['source'], 'claude_stats_cache')
        self.assertNotIn('2026-07-14', out['daily'])
        self.assertEqual(out['daily']['2026-06-10']['source'], 'monitor_hydrated')
        self.assertEqual(out['known_headline_tokens_added'], 0)
        self.assertTrue(all(cb.backfill_checks(out, logs).values()))
        self.assertEqual(out['stats_cache_supplemented_dates'], ['2026-01-14'])


class CoverageTests(unittest.TestCase):
    def test_distinct_raw_headline_log_and_human_coverage_starts(self):
        data = data_fixture()
        evidence = sc.build_stats_evidence(cache_fixture(), data['daily'], PERIOD)
        data['claude_backfill'] = cb.build_backfill({}, [], data['daily'], {}, PERIOD, evidence)
        row = cc.build_coverage_windows(data, 'mac')['mac']['claude']
        self.assertEqual(row['token_start'], '2026-01-14')
        self.assertEqual(row['log_token_start'], '2026-07-14')
        self.assertEqual(row['prompt_start'], '2026-01-15')
        self.assertEqual(row['comparable_headline_start'], '2026-07-14')
        self.assertNotIn('2026-03', row['token_recorded_months'])

    def test_common_major_window_and_stricter_all_tool_window(self):
        out = cc.fair_compare(data_fixture())
        self.assertEqual(out['start'], '2026-10-10')
        self.assertEqual(out['all_token_tools_comparison']['start'], '2026-11-10')
        self.assertNotIn('goose', out['all_token_tools_comparison']['required_tools'])
        self.assertEqual(out['overall']['headline_tokens'], 90)
        self.assertAlmostEqual(sum(r['share'] for r in out['overall']['models'].values()), 1)

    def test_unknown_cache_semantics_moves_comparable_tail_forward(self):
        data = data_fixture()
        data['claude_backfill']['daily']['2026-10-12'] = {
            'source': 'monitor_hydrated', 'headline_tokens': None, 'raw_total_tokens': 999999}
        out = cc.fair_compare(data)
        self.assertEqual(out['start'], '2026-10-13')
        self.assertEqual(out['overall']['headline_tokens'], 45)
        self.assertFalse(out['estimated_tokens_included'])

    def test_multimodel_monitor_headline_stays_unattributed(self):
        data = data_fixture()
        data['claude_backfill']['daily']['2026-10-11'] = {'source': 'monitor_cache',
            'headline_tokens': 15, 'raw_total_tokens': 115,
            'model_tokens_including_cache_read': {'claude-a': 100, 'claude-b': 15}}
        out = cc.fair_compare(data)
        self.assertEqual(out['overall']['models']['unknown(claude_backfill)']['headline_tokens'], 15)
        self.assertEqual(sum(v['headline_tokens'] for v in out['overall']['models'].values()), 105)

    def test_full_year_months_zero_future_and_tie_winners(self):
        out = cc.prompt_months(data_fixture())
        self.assertEqual(len(out['monthly']), 12)
        self.assertEqual(out['monthly']['2026-01']['top_tool'], 'claude')
        self.assertEqual(out['monthly']['2026-10']['top_tools'], ['claude', 'codex'])
        self.assertIsNone(out['monthly']['2026-03']['top_tool'])
        self.assertFalse(out['monthly']['2026-12']['observed'])

    def test_human_ledger_uses_habits_selection_not_all_session_inputs(self):
        p = parse.Parser(ROOT / 'tmp' / 'nonexistent', 'test')
        t = parse.stamp('2026-07-01T00:00:00Z')
        human = p.session('codex', 'human', '/synthetic/test', 'interactive')
        auto = p.session('codex', 'auto', '/synthetic/test', 'exec')
        p.message(human, t)
        p.message(auto, t)
        p.prompt(human, t, '설명해줘', 'codex_interactive')
        p.prompt(auto, t, '자동 실행')
        p.prompt(human, t, '<task-notification>automatic</task-notification>', 'codex_interactive')
        out = p.finalize()
        self.assertEqual(out['human_prompts_daily']['2026-07-01']['codex'], 1)
        self.assertEqual(out['totals']['prompts'], 3)
        self.assertTrue(out['validation']['all_passed'])


def calibration_fixture(ratios):
    data = {'period': PERIOD, 'tools': {'claude': {}}, 'daily': {},
            'human_prompts_daily': {'2026-03-01': {'claude': 10}}, 'claude_backfill': {'daily': {}}}
    for n, ratio in enumerate(ratios, 6):
        day = f'2026-{n:02}-01'
        data['daily'][day] = {'claude': {'tokens': {'input_noncache': ratio * 10}}}
        data['human_prompts_daily'][day] = {'claude': 10}
    return data


class EstimateTests(unittest.TestCase):
    def estimate(self, data):
        return cc.claude_estimate(data, cc.prompt_months(data))

    def test_stable_six_month_ratios_make_quartile_range_separate(self):
        data = calibration_fixture([100, 110, 120, 130, 140, 150])
        before = copy.deepcopy(data)
        out = self.estimate(data)
        self.assertLess(out['coefficient_of_variation'], .5)
        self.assertEqual(out['ratio_quartiles']['p25'], 112.5)
        self.assertEqual(out['ratio_quartiles']['p75'], 137.5)
        self.assertEqual(out['estimates']['2026-03']['headline_tokens_range'], [1125, 1375])
        self.assertTrue(out['estimates']['2026-03']['estimated'])
        self.assertEqual(data, before)

    def test_population_cv_exact_threshold_is_included(self):
        out = self.estimate(calibration_fixture([1, 1, 1, 3, 3, 3]))
        self.assertEqual(out['coefficient_of_variation'], .5)
        self.assertIn('2026-03', out['estimates'])

    def test_cv_above_threshold_skips_estimate(self):
        out = self.estimate(calibration_fixture([1, 1, 1, 1, 1, 100]))
        self.assertGreater(out['coefficient_of_variation'], .5)
        self.assertEqual(out['estimates'], {})
        self.assertIn('exceeds', out['skipped_reason'])

    def test_month_already_having_stats_records_is_never_estimated(self):
        data = calibration_fixture([100] * 6)
        data['claude_backfill']['daily']['2026-03-02'] = {'source': 'claude_stats_cache',
            'headline_tokens': None, 'raw_total_tokens': 100, 'ratio_converted_headline_tokens': 500}
        out = self.estimate(data)
        self.assertEqual(out['estimates'], {})
        self.assertIn('2026-03', out['observed_months_not_estimated'])

    def test_unknown_june_and_converted_july_do_not_fake_calibration(self):
        data = calibration_fixture([100] * 6)
        data['daily'].pop('2026-06-01')
        data['daily'].pop('2026-07-01')
        data['claude_backfill']['daily'] = {
            '2026-06-01': {'source': 'monitor_hydrated', 'headline_tokens': None, 'raw_total_tokens': 100},
            '2026-07-01': {'source': 'claude_stats_cache', 'headline_tokens': None, 'raw_total_tokens': 100,
                          'ratio_converted_headline_tokens': 500}}
        out = self.estimate(data)
        self.assertIsNone(out['coefficient_of_variation'])
        self.assertEqual(out['monthly_ratios']['2026-07']['actual_headline_tokens'], 0)
        self.assertEqual(out['monthly_ratios']['2026-07']['ratio_converted_headline_tokens_separate'], 500)
        self.assertEqual(out['estimates'], {})

    def test_missing_human_denominator_does_not_produce_infinity(self):
        data = calibration_fixture([100] * 6)
        del data['human_prompts_daily']['2026-06-01']
        out = self.estimate(data)
        self.assertIsNone(out['monthly_ratios']['2026-06']['actual_headline_tokens_per_prompt'])
        self.assertIsNone(out['coefficient_of_variation'])


class MergePeriodTests(unittest.TestCase):
    def test_stats_precedes_monitor_globally_and_copies_are_not_added(self):
        a, b = fixture('a'), fixture('b')
        evidence = sc.build_stats_evidence(cache_fixture(), {}, PERIOD)
        a['claude_backfill'] = cb.build_backfill({}, [], a['daily'], {}, PERIOD, evidence)
        b['claude_backfill'] = cb.build_backfill({}, [{'date': '2026-01-14', 'total_tokens': 999}],
                                               b['daily'], {}, PERIOD)
        out = merge.merge({'b': b, 'a': a}, PRICES)
        self.assertEqual(out['claude_backfill']['daily']['2026-01-14']['source'], 'claude_stats_cache')
        self.assertTrue(out['claude_stats_cache_used'])
        self.assertEqual(out['claude_backfill']['unconverted_raw_tokens_added'], 40)
        self.assertEqual(out['totals']['headline_tokens'], 120)
        self.assertEqual(out['model_adoption']['claude-test']['value'], '2026-01-14')
        self.assertEqual(set(out['coverage_windows']), {'a', 'b'})
        self.assertTrue(out['validation']['all_passed'])


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--exclusions', required=True, type=Path)
    args = ap.parse_args()
    parse.load_exclusions([], args.exclusions)
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(name)
        for name in ('test_parse', 'test_merge', 'test_task7', 'test_task8'))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    raise SystemExit(not result.wasSuccessful())
