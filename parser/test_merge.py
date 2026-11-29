"""Synthetic merge/cost regressions; no real conversation content."""
import copy
import datetime as D
import json
import tempfile
import extra_stats
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
import unittest

import merge
import parse


def fixture(device='a', tokens=None, model='gpt-5', sid='same', legacy=False, project_name='project'):
    p = parse.Parser(Path(__file__).parent/'tmp', device)
    s = p.session('codex', sid, '/synthetic/' + project_name, 'interactive')
    p.usage(s, parse.stamp('2026-01-02T00:00:00Z'), model, tokens or {
        'input_noncache': 100, 'output': 20, 'cache_write': 0, 'cache_read': 80, 'reasoning': 10})
    p.codex_totals.append({'last': dict(s['tokens']), 'period_deltas': dict(s['tokens'])})
    out = p.finalize()
    out['incomplete'] = False
    if legacy:
        for s in out['sessions']:
            s.pop('usage_by_day_model', None)
            s.pop('activity_dates', None)
    return out


PRICES = {'gpt-5': {'input_cost_per_token': .01, 'output_cost_per_token': .02,
                    'cache_read_input_token_cost': .001, 'cache_creation_input_token_cost': .015}}


class MergeTests(unittest.TestCase):
    def classified(self, device, raw_id, text):
        p = parse.Parser(Path(__file__).parent/'tmp', device)
        s = p.session('codex', raw_id, '/synthetic/project', 'interactive')
        t = parse.stamp('2026-01-02T00:00:00Z')
        p.message(s, t)
        p.prompt(s, t, text, 'codex_interactive')
        result = p.finalize()
        result['incomplete'] = False
        return result

    def test_classification_missing_devices_and_recomputed_ratios(self):
        mac = self.classified('mac', 'one', '버튼 디자인 좋아')
        old = fixture('windows', sid='legacy')
        old.pop('topics')
        old.pop('emotions')
        out = merge.merge({'mac': mac, 'windows': old}, PRICES)
        self.assertEqual(out['topics']['coverage_label'], 'mac 만')
        self.assertEqual(out['topics']['missing_devices'], ['windows'])
        self.assertEqual(out['topics']['prompt_count'], 1)
        self.assertEqual(out['cards']['emotions']['signals']['satisfaction']['prompt_count'], 1)
        other = self.classified('wsl', 'two', '코드 버그 씨발 왜 안 돼')
        original = copy.deepcopy(mac)
        out = merge.merge({'mac': mac, 'wsl': other, 'windows': old}, PRICES)
        self.assertEqual(mac, original)
        self.assertEqual(out['topics']['prompt_count'], 2)
        self.assertEqual(out['topics']['session_count'], 2)
        self.assertEqual(out['topics']['categories']['ui_design']['prompt_ratio'], .5)
        self.assertEqual(out['topics']['categories']['ui_design']['monthly']['2026-01']['prompt_ratio'], .5)
        self.assertEqual(out['emotions']['signals']['profanity']['prompt_ratio'], .5)
        self.assertEqual(out['emotions']['signals']['satisfaction']['hourly_ratio']['9'], .5)
        self.assertEqual(out['topics']['categories']['ui_design']['top_projects_3'], ['project'])
        self.assertEqual(set(out['topics']['quality_by_device']), {'mac', 'wsl'})
        self.assertTrue(out['validation']['all_passed'])

    def test_classification_all_legacy_and_additive_observation_basis(self):
        old = fixture()
        old.pop('topics')
        old.pop('emotions')
        self.assertEqual(merge.merge_classification({'old': old}), {'topics': None, 'emotions': None})
        data = self.classified('mac', 'shared', '코드 버그 좋아')
        out = merge.merge({'mac': data, 'wsl': copy.deepcopy(data)}, PRICES)
        self.assertEqual(out['totals']['sessions'], 1)
        self.assertEqual(out['topics']['prompt_count'], 2)
        self.assertFalse(out['topics']['cross_device_prompt_dedup_available'])

    def test_deduplicate_copies_and_preserve_source_devices(self):
        devices = {'a': fixture(), 'b': fixture('b', legacy=True)}
        original = copy.deepcopy(devices)
        out = merge.merge(devices, PRICES)
        self.assertEqual(devices, original)
        self.assertEqual(out['devices'], original)
        self.assertEqual(out['totals']['sessions'], 1)
        self.assertEqual(out['deduplication']['count'], 1)
        self.assertEqual(out['totals']['tokens']['input_noncache'], 100)
        self.assertTrue(out['validation']['all_passed'])

    def test_cost_cache_savings_and_reasoning_not_added_twice(self):
        out = merge.merge({'a': fixture()}, PRICES)
        self.assertAlmostEqual(out['costs']['total']['usd'], 1.48)
        self.assertAlmostEqual(out['costs']['cache_read_savings']['usd'], .72)
        self.assertAlmostEqual(out['costs']['total']['krw'], 1.48*1335.52, places=3)
        self.assertEqual(out['cards']['tokens']['headline'], 120)

    def test_normalization_and_explicit_estimate(self):
        p = merge.Pricing({**PRICES, 'gpt-5.3-codex': PRICES['gpt-5']})
        m = p.match('anthropic/gpt-5-20261129-tiered-high-fast')
        self.assertEqual(m['price_key'], 'gpt-5')
        self.assertFalse(m['estimated'])
        m = p.match('gpt-5.3-codex-spark')
        self.assertTrue(m['estimated'])
        self.assertIn('proxy', m['reason'])
        self.assertEqual(p.match('codex-auto-review')['status'], 'unmatched')
        self.assertEqual(p.match('unknown(codex)')['status'], 'unknown_excluded')

    def test_unknown_tokens_retained_cost_excluded(self):
        out = merge.merge({'a': fixture(model='unknown(codex)')}, PRICES)
        self.assertEqual(out['costs']['total']['usd'], 0)
        self.assertEqual(out['totals']['tokens']['cache_read'], 80)
        self.assertEqual(len(out['costs']['unknown_excluded']), 1)

    def test_missing_cache_rate_is_not_silently_free(self):
        p = merge.Pricing({'gpt-5': {'input_cost_per_token': .01, 'output_cost_per_token': .02}})
        match = p.match('gpt-5')
        cost, saved = p.cost({'input_noncache': 10, 'cache_read': 90}, match)
        self.assertEqual(cost, Decimal('1.00'))
        self.assertEqual(saved, 0)
        self.assertTrue(match['estimated'])

    def test_legacy_transport_respects_time_and_marginals(self):
        p = parse.Parser(Path(__file__).parent/'tmp', 'a')
        s1 = p.session('codex', 'long', '/p/long')
        s2 = p.session('codex', 'short', '/p/short')
        p.usage(s1, parse.stamp('2026-01-02T00:00:00Z'), 'gpt-5', {'input_noncache': 30})
        p.usage(s1, parse.stamp('2026-01-03T00:00:00Z'), 'gpt-5', {'input_noncache': 70})
        p.usage(s2, parse.stamp('2026-01-02T00:00:00Z'), 'gpt-5', {'input_noncache': 50})
        out = p.finalize()
        for s in out['sessions']:
            s.pop('usage_by_day_model')
        ledgers = merge.legacy_ledger(out, [])
        short = ledgers[s2['id']]
        self.assertEqual(set(short), {'2026-01-02'})
        self.assertEqual(short['2026-01-02']['gpt-5']['input_noncache'], 50)
        self.assertEqual(merge.summed(t for ms in ledgers[s1['id']].values() for t in ms.values()), s1['tokens'])

    def test_largest_remainder_and_today_streak(self):
        self.assertEqual(sum(merge.percentages({'a': 1, 'b': 1, 'c': 1}).values()), 100)
        self.assertEqual(merge.streaks(['2026-11-27', '2026-11-28'], '2026-11-29')['current_days'], 0)
        self.assertEqual(merge.streaks(['2026-11-27', '2026-11-28'], '2026-11-28')['longest_days'], 2)

    def test_invalid_device_rejected(self):
        d = fixture()
        d['totals']['tokens']['output'] += 1
        with self.assertRaises(ValueError):
            merge.merge({'a': d}, PRICES)

    def test_exclusions_flag_validation_without_subtracting_or_mutating(self):
        devices = {'a': fixture(project_name='private-project-7'),
                   'b': fixture('b', sid='other', project_name='SunnyTodoList')}
        original = copy.deepcopy(devices)
        baseline = merge.merge(devices, PRICES)
        out = merge.merge(devices, PRICES, exclude_projects={'private-project-7', 'todo'})
        self.assertEqual(devices, original)
        self.assertFalse(out['validation']['all_passed'])
        self.assertFalse(out['validation']['checks']['excluded_projects_absent'])
        for key in ('totals', 'models', 'daily', 'sessions', 'costs', 'projects', 'devices'):
            self.assertEqual(out[key], baseline[key], key)
        warnings = [s for s in out['uncertainties'] if 'exclusion validation failed' in s]
        self.assertEqual(len(warnings), 1)
        self.assertIn('1 excluded project(s)', warnings[0])
        self.assertNotIn('private-project-7', warnings[0])
        self.assertNotIn('todo', warnings[0])
        folded = merge.merge({'b': devices['b']}, PRICES,
                             exclude_projects={'todo', 'sunnytodolist'})
        self.assertFalse(folded['validation']['all_passed'])
        self.assertFalse(folded['validation']['checks']['excluded_names_absent'])

    def test_exclusions_check_history_and_auxiliary_project_references(self):
        fields = [
            {'history_inputs': {'claude': {'projects': {'secret-folder': 2}}}},
            {'topics': {'categories': {'code': {'by_project': {'secret-folder': 2}}}}},
            {'extra': {'first_last_prompts': {'first': {'project': 'secret-folder'}}}},
            {'extra': {'claude_agent_types': {'x': {'by_project': {'secret-folder': 1}}}}},
            {'top_projects_3': ['secret-folder']},
            {'longest_projects_5': [{'name': 'secret-folder'}]},
            {'one_day_project_list': [{'name': 'secret-folder'}]},
            {'subagent_roster': {'x': {'representative_project': 'secret-folder'}}}]
        for field in fields:
            with self.subTest(field=field):
                self.assertEqual(merge.retained_excluded_projects(field, {'secret-folder'}), {'secret-folder'})
        data = fixture()
        data['history_inputs'] = {'claude': {'projects': {'secret-folder': 2}, 'daily': {}}}
        out = merge.merge({'a': data}, PRICES, exclude_projects={'secret-folder'})
        self.assertFalse(out['validation']['all_passed'])
        # Do not treat model names, text excerpts or arbitrary substrings as projects.
        self.assertFalse(merge.retained_excluded_projects(
            {'models': {'secret-folder': {}}, 'project': 'a-secret-folder',
             'sensitive_first_last': {'first': 'secret-folder'}}, {'secret-folder'}))

    def test_exclusions_propagate_only_session_counts_on_clean_input(self):
        a, b = fixture(), fixture('b', sid='other')
        a['excluded'] = {'sessions': 3}
        b['excluded'] = {'sessions': 2}
        out = merge.merge({'a': a, 'b': b}, PRICES, exclude_projects={'todo'})
        self.assertEqual(out['excluded'], {'sessions': 5})
        self.assertTrue(out['validation']['all_passed'])
        self.assertNotIn('todo', json.dumps(out))

    def test_exclusion_cli_fails_privately_and_preserves_existing_output(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent / 'tmp') as directory:
            root = Path(directory)
            source, excluded, output = (root / name for name in ('input.json', 'exclusions.txt', 'output.json'))
            source.write_text(json.dumps({'a': fixture(project_name='secret-folder')}))
            excluded.write_text('# comment\nsecret-folder\n')
            output.write_text('existing output')
            for options in (['--exclusions', str(excluded)],
                            ['--exclude-project', 'missing', '--exclude-project', 'secret-folder']):
                result = subprocess.run([sys.executable, str(Path(merge.__file__)), str(source),
                    '--out', str(output), *options], capture_output=True, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn('1 excluded project(s)', result.stderr)
                self.assertIn('validation failed', result.stderr)
                self.assertNotIn('secret-folder', result.stdout + result.stderr)
                self.assertEqual(output.read_text(), 'existing output')



    def extra_fixture(self, device, texts, sid=None, kind='interactive'):
        p=parse.Parser(Path(__file__).parent/'tmp',device)
        s=p.session('codex',sid or device,'/synthetic/project',kind)
        for i,text in enumerate(texts):
            t=parse.stamp('2026-01-02T00:00:00Z') + D.timedelta(minutes=i)
            p.message(s,t)
            p.prompt(s,t,text,'codex_interactive' if kind=='interactive' else None)
        out=p.finalize()
        out['incomplete']=False
        return out

    def test_extra_merge_exact_weighted_median_ratios_and_missing_devices(self):
        mac=self.extra_fixture('mac',['aa','aaaa','aaaaaa','씨발 왜 안 돼'])
        wsl=self.extra_fixture('wsl',['a'*100])
        old=fixture('windows',sid='legacy')
        old.pop('extra')
        devices={'mac':mac,'wsl':wsl,'windows':old}
        original=copy.deepcopy(devices)
        out=merge.merge(devices,PRICES)
        self.assertEqual(devices,original)
        self.assertEqual(out['anger']['coverage_devices'],['mac','wsl'])
        self.assertEqual(out['anger']['missing_devices'],['windows'])
        self.assertEqual(out['anger']['anger_ratio'],.2)
        self.assertEqual(out['anger']['by_model']['unknown(codex)']['prompt_count'],5)
        month=out['monthly_prompt_lengths']['2026-01']
        self.assertEqual(month['prompt_count'],5)
        self.assertEqual(month['median_chars'],6)
        self.assertEqual(month['mean_chars'],sum(map(len,['aa','aaaa','aaaaaa','씨발 왜 안 돼','a'*100]))/5)
        self.assertEqual(out['first_last_prompts']['last']['device'],'mac')
        self.assertTrue(out['validation']['all_passed'])

    def test_extra_phrase_hash_merge_thresholds_and_privacy_limits(self):
        many=self.extra_fixture('many',[f'후보 {i:02}' for i in range(35)]*3)
        single=merge.merge({'many':many},PRICES)
        self.assertEqual(single['sensitive_top_phrases'],many['extra']['sensitive_top_phrases'])
        self.assertEqual(single['extra']['phrase_unavailable_label_count'],0)
        mac=self.extra_fixture('mac',['계속 진행해']*3)
        wsl=self.extra_fixture('wsl',['계속 진행해']*2)
        out=merge.merge({'mac':mac,'wsl':wsl},PRICES)
        self.assertEqual(out['sensitive_top_phrases'],[{'phrase':'계속 진행해','count':5}])
        self.assertEqual(out['extra']['phrase_unavailable_label_count'],0)
        # Local source limits prohibit exporting raw text for under-threshold
        # candidates; never invent a global phrase label when hashes reach 3.
        a=self.extra_fixture('a',['미노출 후보']*2)
        b=self.extra_fixture('b',['미노출 후보'])
        out=merge.merge({'a':a,'b':b},PRICES)
        self.assertEqual(out['sensitive_top_phrases'],[])
        self.assertEqual(out['extra']['phrase_unavailable_label_count'],1)
        self.assertNotIn('미노출 후보',json.dumps(a['extra']['phrase_counts_by_hash'],ensure_ascii=False))

    def test_phrase_group_merge_counts_distinct_variants_and_global_representative(self):
        mac = self.extra_fixture('mac', ['진행해'] * 4 + ['응 진행'] + ['좋아 진행해'])
        wsl = self.extra_fixture('wsl', ['진행해'] * 3 + ['진행'] * 2 + ['응 진행'])
        original = copy.deepcopy({'mac': mac, 'wsl': wsl})
        out = merge.merge({'mac': mac, 'wsl': wsl}, PRICES)
        self.assertEqual(out['sensitive_top_phrase_groups'], [
            {'phrase': '진행해', 'count': 12, 'variant_count': 4}])
        self.assertEqual(out['extra']['phrase_group_unavailable_label_count'], 0)
        self.assertEqual({'mac': mac, 'wsl': wsl}, original)
        single = merge.merge({'mac': mac}, PRICES)
        self.assertEqual(single['sensitive_top_phrase_groups'], mac['extra']['sensitive_top_phrase_groups'])
        self.assertTrue(out['validation']['all_passed'])

    def test_phrase_group_merge_does_not_guess_unexposed_global_representative(self):
        # The global winning variant is locally second on both devices.
        a = self.extra_fixture('a', ['응 진행해'] * 4 + ['진행해'] * 3)
        b = self.extra_fixture('b', ['좋아 진행해'] * 4 + ['진행해'] * 3)
        out = merge.merge({'a': a, 'b': b}, PRICES)
        self.assertEqual(out['sensitive_top_phrase_groups'], [])
        self.assertEqual(out['extra']['phrase_group_unavailable_label_count'], 1)
        a = self.extra_fixture('a', ['응 진행해'])
        b = self.extra_fixture('b', ['응 진행해', '진행'])
        out = merge.merge({'a': a, 'b': b}, PRICES)
        self.assertEqual(out['sensitive_top_phrase_groups'], [])
        self.assertEqual(out['extra']['phrase_group_unavailable_label_count'], 1)
        self.assertNotIn('응 진행해', json.dumps(a['extra']['phrase_group_counts_by_hash'], ensure_ascii=False))

    def test_spoken_endpoint_and_group_coverage_excludes_legacy_selection(self):
        mac = self.extra_fixture('mac', ['/compact secret', '처음 요청을 확인해', '좋아', '/clear'])
        legacy = self.extra_fixture('wsl', ['새 규칙이 없는 자료'])
        legacy['extra'].pop('prompt_selection_version')
        legacy['extra'].pop('phrase_group_counts_by_hash')
        legacy['extra'].pop('sensitive_top_phrase_groups')
        legacy['extra']['first_last_prompts']['first']['timestamp'] = '2026-01-01T00:00:00+09:00'
        legacy['extra']['first_last_prompts']['last']['timestamp'] = '2026-11-01T00:00:00+09:00'
        out = merge.merge({'mac': mac, 'wsl': legacy}, PRICES)
        self.assertEqual(out['sensitive_first_last'], {'first': '처음 요청을 확인해', 'last': '처음 요청을 확인해'})
        self.assertEqual(out['first_slash_command'], '/compact')
        self.assertEqual(out['extra']['prompt_selection_coverage_devices'], ['mac'])
        self.assertEqual(out['extra']['prompt_selection_missing_devices'], ['wsl'])
        self.assertEqual(out['extra']['phrase_group_coverage_devices'], ['mac'])
        self.assertEqual(out['extra']['phrase_group_missing_devices'], ['wsl'])

    def test_first_slash_merge_uses_time_and_keeps_only_command_name(self):
        a = self.extra_fixture('a', ['먼저 작업을 확인해', '/clear private'])
        b = self.extra_fixture('b', ['/compact private'])
        out = merge.merge({'a': a, 'b': b}, PRICES)
        self.assertEqual(out['first_slash_command'], '/compact')
        self.assertEqual(out['first_last_prompts']['first']['device'], 'a')
        self.assertEqual(out['first_last_prompts']['last']['device'], 'a')
        self.assertTrue(out['validation']['all_passed'])

    def test_extra_project_spans_one_day_sort_longest_sessions_and_roster_dedup(self):
        p=parse.Parser(Path(__file__).parent/'tmp','mac')
        def activity(raw,project,kind,times):
            s=p.session('codex',raw,'/p/'+project,kind)
            for time in times:
                p.message(s,parse.stamp(time))
            return s
        a=activity('long','long','interactive',['2026-01-02T00:00:00Z','2026-01-02T00:20:00Z','2026-06-02T00:00:00Z'])
        b=activity('exec','solo','exec',['2026-02-01T00:00:00Z','2026-02-01T00:30:00Z'])
        c=activity('sub','tiny','subagent',['2026-03-01T00:00:00Z','2026-03-01T00:01:00Z'])
        a['tokens']['output']=3
        b['tokens']['output']=9
        c['tokens']['output']=1
        # Use zero token fixtures for the normal accounting path, then inspect
        # card sorting independently with token values after finalization.
        for s in (a,b,c):
            s['tokens']['output']=0
        mac=p.finalize()
        out=merge.merge({'mac':mac,'wsl':copy.deepcopy(mac)},PRICES)
        self.assertEqual(out['longest_projects_5'][0]['name'],'long')
        self.assertEqual(out['longest_projects_5'][0]['span_days'],151)
        self.assertEqual(out['longest_projects_5'][0]['usage_days'],2)
        self.assertEqual(out['one_day_projects_by_month']['2026-02'], 1)
        self.assertEqual(out['one_day_projects_by_month']['2026-03'], 1)
        self.assertEqual(sum(out['one_day_projects_by_month'].values()), 2)
        self.assertNotIn('one_day_project_list', out)
        self.assertEqual(out['longest_sessions_3'][0]['active_seconds'],1800)
        self.assertEqual(out['longest_sessions_3'][0]['message_count'],2)
        roster=out['subagent_roster']
        self.assertEqual(roster['types']['codex:exec']['call_count'],1)
        self.assertEqual(roster['types']['codex:subagent']['call_count'],1)
        self.assertEqual(roster['codex_exec_sessions_by_device'],{'mac':1,'wsl':0})
        self.assertEqual(roster['types']['codex:exec']['representative_project'],'solo')
        projects=copy.deepcopy(out['projects'])
        projects['solo']['tokens']['output']=2
        projects['tiny']['tokens']['output']=4
        cards=extra_stats.project_session_cards(out['sessions'],projects)
        self.assertEqual(cards['one_day_projects_by_month'], out['one_day_projects_by_month'])
        self.assertNotIn('one_day_project_list', cards)

    def test_extra_legacy_only_reports_missing_prompt_coverage(self):
        old=fixture()
        old.pop('extra')
        out=merge.merge({'a':old},PRICES)
        self.assertIsNone(out['anger'])
        self.assertIsNone(out['monthly_prompt_lengths'])
        self.assertEqual(out['extra']['missing_devices'],['a'])
        self.assertEqual(len(out['longest_sessions_3']),1)
        self.assertTrue(out['validation']['all_passed'])

    def test_web_tables_local_only_totals_and_excluded_account_and_gemini(self):
        text='account: synthetic@example.org\n## Chrome\n'
        text+='| 도메인 | '+ ' | '.join(f'{m}월' for m in range(1,12))+' | 합계 |\n'
        text+='|---|'+'---:|'*12+'\n'
        text+='| chatgpt.com | '+' | '.join(['1']*11)+' | 11 |\n'
        text+='### 월별 고유 대화 수\n| 월 | ChatGPT | Claude² | Perplexity |\n|---|---:|---:|---:|\n'
        text+=''.join(f'| {m}월 | 1 | 2 | 0 |\n' for m in range(1,12))
        text+='## Gemini 앱 활동\n| 월 | 프롬프트 수 |\n| 1월 | 999 |\n'
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent/'tmp') as directory:
            path=Path(directory)/'activity.txt'
            path.write_text(text)
            web=extra_stats.parse_web_activity(path)
            out=merge.merge({'mac':fixture('mac')},PRICES,web_activity_path=path)
            self.assertEqual(out['web_activity'],web)
            self.assertEqual(web['total_visits'],11)
            self.assertEqual(web['conversation_totals']['claude.ai'],22)
            self.assertEqual(web['source'],'Google 내 활동 Chrome 기록')
            self.assertNotIn('synthetic@example.org',json.dumps(web))
            self.assertNotIn('999',json.dumps(web))
            self.assertTrue(out['validation']['checks']['web_monthly_visits_conserved'])
            self.assertEqual(set(web['conversation_totals']),{'chatgpt.com','claude.ai','perplexity.ai'})
            self.assertEqual(web['period']['end'],'2026-11-30')
            self.assertEqual(extra_stats.parse_web_activity(path,'2026-11-15')['period']['end'],'2026-11-15')
            path.write_text(text.replace('Perplexity','Unlisted'))
            with self.assertRaises(ValueError):
                extra_stats.parse_web_activity(path)
            path.write_text(text.replace('| 11 |','| 12 |'))
            with self.assertRaises(ValueError):
                extra_stats.parse_web_activity(path)


if __name__ == '__main__':
    unittest.main()
