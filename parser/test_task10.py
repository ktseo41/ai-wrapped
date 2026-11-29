"""Offline aggregate-only correction regressions; synthetic prompt fixtures."""
import argparse
import copy
import datetime as D
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import delegated_correction as dc
import extra_stats
import merge
import parse
from test_merge import PRICES

ROOT = Path(__file__).resolve().parent
T = D.datetime(2026, 3, 14, 10, tzinfo=dc.KST)


def session(i, seconds=0, tool='grok', model='gpt-5', kind='unknown', prompts=1):
    return {'id': str(i), 'tool': tool, 'models': [model], 'kind': kind,
            'prompt_count': prompts, 'response_count': 1,
            'start': (T + D.timedelta(seconds=seconds)).isoformat(),
            'end': (T + D.timedelta(seconds=seconds + 1)).isoformat()}


def legacy_fixture(device='wsl', n=30, control=True):
    p = parse.Parser(ROOT / 'tmp', device)
    for i in range(n):
        t = T + D.timedelta(seconds=i * 2)
        s = p.session('grok', device + str(i), '/synthetic/cohort')
        p.message(s, t)
        p.prompt(s, t, '왜 안 돼 코드 테스트' if i % 2 else '코드 테스트',
                 'grok', input_mode='interactive')
        p.usage(s, t + D.timedelta(seconds=1), 'gpt-5', {'input_noncache': 10, 'output': 2})
    if control:
        t = T + D.timedelta(hours=3)
        s = p.session('grok', device + 'control', '/synthetic/control', 'interactive')
        p.message(s, t)
        p.prompt(s, t, '진행해', 'grok', input_mode='interactive')
        p.usage(s, t + D.timedelta(seconds=1), 'gpt-6.2-sol', {'input_noncache': 7, 'output': 3})
    data = p.finalize()
    data['incomplete'] = False
    data.pop('human_input_selection_version')
    return data


class DetectionTests(unittest.TestCase):
    def detect(self, sessions, **kwargs):
        return dc.detect_cohorts({'wsl': {'sessions': sessions, **kwargs}})[0]

    def test_19_20_and_inclusive_hour_boundary(self):
        self.assertEqual(self.detect([session(i) for i in range(19)]), [])
        rows = [session(i) for i in range(19)] + [session(19, 3600)]
        self.assertEqual(len(self.detect(rows)[0]['sessions']), 20)
        rows[-1] = session(19, 3601)
        self.assertEqual(self.detect(rows), [])

    def test_whole_day_tails_explicitly_distinguished_from_strict_window(self):
        rows = [session(i, i) for i in range(20)] + [session(20, 20000)]
        c = self.detect(rows)[0]
        self.assertEqual(len(c['sessions']), 21)
        self.assertEqual(c['strict_window_sessions'], 20)

    def test_tool_model_and_korean_day_are_separate(self):
        for key, value in [('tool', 'goose'), ('models', ['gpt-6.2-sol'])]:
            rows = [session(i, i) for i in range(20)]
            for s in rows[10:]:
                s[key] = value
            self.assertEqual(self.detect(rows), [])
        rows = [session(i, i) for i in range(10)] + [session(i, 86400 + i) for i in range(10, 20)]
        self.assertEqual(self.detect(rows), [])
        # UTC timestamps are converted before grouping by the Korean date.
        rows = [session(i, i) for i in range(20)]
        for s in rows:
            for key in ('start', 'end'):
                s[key] = D.datetime.fromisoformat(s[key]).astimezone(D.timezone.utc).isoformat()
        self.assertIn('2026-03-14', self.detect(rows)[0]['dates'])

    def test_explicit_modes_and_multiple_inputs_do_not_supply_threshold(self):
        for kind in ('interactive', 'exec', 'subagent'):
            self.assertEqual(self.detect([session(i, i, kind=kind) for i in range(30)]), [])
        rows = [session(i, i) for i in range(19)] + [session(19, 19, prompts=2)]
        self.assertEqual(self.detect(rows), [])
        self.assertEqual(self.detect([session(i, i) for i in range(30)], human_input_selection_version=3), [])

    def test_missing_unknown_multimodel_or_invalid_times_are_not_guessed(self):
        for change in ({'models': []}, {'models': ['unknown(grok)']},
                       {'models': ['a', 'b']}, {'response_count': 0},
                       {'start': 'bad'}, {'start': '2026-03-14T10:00:00'}):
            self.assertEqual(self.detect([{**session(i), **change} for i in range(30)]), [])


class ProjectionTests(unittest.TestCase):
    def test_exact_counts_and_rank_removed_usage_costs_and_sources_preserved(self):
        data = legacy_fixture()
        original = copy.deepcopy(data)
        baseline = merge.merge({'wsl': data}, PRICES)
        out = merge.merge({'wsl': data}, PRICES, delegated_correction=True)
        self.assertEqual(data, original)
        self.assertEqual(out['devices']['wsl'], original)
        for key in ('totals', 'costs', 'sessions', 'daily', 'models', 'tools', 'projects', 'device_totals'):
            self.assertEqual(out[key], baseline[key], key)
        self.assertEqual(out['anger']['prompt_count'], 1)
        self.assertEqual(out['anger']['anger_count'], 0)
        self.assertEqual(out['anger']['by_model']['gpt-5']['prompt_count'], 0)
        self.assertEqual(out['anger']['by_model']['gpt-5']['anger_count'], 0)
        self.assertEqual(out['anger']['most_scolded_top_5'], [])
        self.assertLessEqual(out['anger']['daily']['2026-03-14']['anger_ratio'], 1)
        self.assertEqual(out['anger']['daily']['2026-03-14']['anger_ratio_denominator'], 31)
        self.assertEqual(out['human_prompts_daily']['2026-03-14']['grok'], 1)
        self.assertEqual(out['prompts_by_tool_month']['monthly']['2026-03']['by_tool']['grok'], 1)
        self.assertEqual(out['topics']['prompt_count'], 1)
        self.assertEqual(out['emotions']['prompt_count'], 1)
        self.assertEqual(out['cards']['habits']['prompt_count'], 1)
        self.assertEqual(out['topics']['categories']['code']['prompt_count'], 0)
        self.assertEqual(out['topics']['categories']['code']['primary_prompt_count'], 0)
        self.assertEqual(out['topics']['categories']['code']['session_count'], 0)
        self.assertTrue(out['validation']['all_passed'])

    def test_unrecoverable_marginals_are_unchanged_and_listed(self):
        data = legacy_fixture()
        base = merge.merge({'wsl': data}, PRICES)
        out = merge.merge({'wsl': data}, PRICES, delegated_correction=True)
        for key in ('hourly', 'previous_ai_tools'):
            self.assertEqual(out['anger'][key], base['anger'][key])
        for key in ('signals', 'hourly'):
            # Unresolved signal counts and their source-population ratios stay.
            if key == 'signals':
                for name, signal in out['emotions'][key].items():
                    for dimension in ('prompt_count', 'monthly', 'daily', 'hourly', 'by_tool'):
                        self.assertEqual(signal[dimension], base['emotions'][key][name][dimension])
                    self.assertEqual(signal['prompt_ratio'], base['emotions'][key][name]['prompt_ratio'])
            else:
                self.assertEqual(out['emotions'][key], base['emotions'][key])
        for key in ('intent_groups', 'sensitive_top_phrases', 'sensitive_top_phrase_groups', 'monthly_prompt_lengths'):
            self.assertEqual(out[key], base[key])
            self.assertIn(key, out['correction_limits'])
        self.assertEqual(out['cards']['time_distribution'], base['cards']['time_distribution'])
        self.assertIn('time_distribution', out['correction_limits'])
        self.assertIn('anger.hourly', out['correction_limits'])
        self.assertTrue(all('dimension' in row for row in out['delegated_correction']['limits']))

    def test_unproven_human_model_identity_skips_all_subtraction(self):
        data = legacy_fixture()
        # An additional model-bearing session prevents an exact whole-model join.
        data['sessions'].append({**data['sessions'][0], 'id': 'extra', 'prompt_count': 0,
                                'tokens': merge.zero()})
        base = merge.merge({'wsl': data}, PRICES)
        out = merge.merge({'wsl': data}, PRICES, delegated_correction=True)
        self.assertEqual(out['anger'], base['anger'])
        self.assertEqual(out['delegated_correction']['applied'], [])
        self.assertEqual(len(out['delegated_correction']['skipped']), 1)
        self.assertIn('cohort_human_prompt_join', out['correction_limits'])

    def test_history_project_inputs_prevent_false_category_saturation(self):
        for history in ({'count': 1, 'projects': {'cohort': 1}, 'daily': {}},
                        {'count': 1, 'daily': {}}):
            with self.subTest(history=history):
                data = legacy_fixture()
                data.setdefault('history_inputs', {})['claude'] = history
                out = merge.merge({'wsl': data}, PRICES, delegated_correction=True)
                # A category count equalling raw session inputs is insufficient
                # when another input source could supply that category.
                self.assertEqual(out['topics']['categories']['code']['prompt_count'], 30)
                self.assertIn('topics.categories.code.remaining_membership', out['correction_limits'])
                self.assertTrue(out['validation']['all_passed'])

    def test_ambiguous_input_day_is_not_assigned_to_start(self):
        data = {'human_prompts_daily': {'2026-03-14': {'grok': 2}, '2026-03-15': {'grok': 2}}}
        s = session(1)
        s['end'] = '2026-03-15T00:10:00+09:00'
        self.assertIsNone(dc.prompt_dates(data, 'grok', [s]))
        data['human_prompts_daily']['2026-03-15']['grok'] = 0
        self.assertEqual(dc.prompt_dates(data, 'grok', [s]), {'2026-03-14': 1})

    def test_midnight_capacity_resolves_crossing_sessions(self):
        data = {'human_prompts_daily': {'2026-03-14': {'grok': 2}, '2026-03-15': {'grok': 1}}}
        first, cross, last = session(0), session(1), session(2, 86400)
        cross['end'] = '2026-03-15T00:10:00+09:00'
        self.assertEqual(dc.prompt_dates(data, 'grok', [first, cross, last]),
                         {'2026-03-14': 2, '2026-03-15': 1})

    def test_opt_in_and_empty_candidate_result(self):
        data = legacy_fixture(n=19)
        base = merge.merge({'windows': data}, PRICES)
        self.assertNotIn('delegated_correction', base)
        out = merge.merge({'windows': data}, PRICES, delegated_correction=True)
        self.assertEqual(out['anger'], base['anger'])
        self.assertEqual(out['delegated_correction']['applied'], [])
        self.assertEqual(out['delegated_correction']['limits'], [])
        self.assertTrue(out['validation']['all_passed'])

    def test_aliases_recomputed_and_double_apply_rejected(self):
        data = legacy_fixture()
        out = merge.merge({'wsl': data}, PRICES, delegated_correction=True)
        self.assertIs(out['anger'], out['extra']['anger'])
        self.assertIs(out['anger'], out['cards']['anger'])
        self.assertIs(out['topics'], out['cards']['topics'])
        self.assertIs(out['prompts_by_tool_month'], out['cards']['prompts_by_tool_month'])
        self.assertTrue(all(parse.classification_checks(out['topics'], out['emotions']).values()))
        self.assertTrue(all(extra_stats.extra_checks(out['extra']).values()))
        with self.assertRaises(ValueError):
            dc.apply_correction(out, {'wsl': data})

    def test_negative_counts_and_corrupted_offsets_fail_validation(self):
        out = merge.merge({'wsl': legacy_fixture()}, PRICES, delegated_correction=True)
        out['anger']['by_model']['gpt-5']['prompt_count'] = -1
        with self.assertRaises(ValueError):
            extra_stats.extra_checks(out['extra'])

    def test_same_model_on_multiple_devices_is_additive(self):
        devices = {name: legacy_fixture(name) for name in ('a', 'b')}
        out = merge.merge(devices, PRICES, delegated_correction=True)
        self.assertEqual(out['anger']['prompt_count'], 2)
        self.assertEqual(out['anger']['anger_count'], 0)
        self.assertEqual(len(out['delegated_correction']['applied']), 2)
        self.assertTrue(out['validation']['all_passed'])

    def test_cli_writes_metadata_and_preserves_local_input(self):
        with tempfile.TemporaryDirectory(dir=ROOT / 'tmp') as directory:
            root = Path(directory)
            src, prices, out = (root / name for name in ('input.json', 'prices.json', 'output.json'))
            src.write_text(json.dumps({'wsl': legacy_fixture()}))
            prices.write_text(json.dumps(PRICES))
            before = hashlib.sha256(src.read_bytes()).hexdigest()
            done = subprocess.run([sys.executable, str(ROOT / 'merge.py'), '--prices', str(prices),
                '--delegated-correction', '--out', str(out), str(src)],
                cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            result = json.loads(out.read_text())
            self.assertEqual(result['delegated_correction']['applied'][0]['human_prompts_removed'], 30)
            self.assertEqual(hashlib.sha256(src.read_bytes()).hexdigest(), before)
            self.assertTrue(result['validation']['all_passed'])


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--exclusions', required=True, type=Path)
    args = ap.parse_args()
    parse.load_exclusions([], args.exclusions)
    suite = unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromName(name) for name in
        ('test_parse', 'test_merge', 'test_task7', 'test_task8', 'test_task9', 'test_task10'))
    success = unittest.TextTestRunner(verbosity=1).run(suite).wasSuccessful()
    raise SystemExit(not success)
