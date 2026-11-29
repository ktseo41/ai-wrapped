"""Synthetic regression tests. No real log content is embedded in fixtures."""
import contextlib
import datetime as D
import io
import json
from pathlib import Path
import tempfile
import sqlite3
import subprocess
import sys
import unittest
import parse
import extra_stats

BASE = Path(__file__).resolve().parent / 'tmp'
BASE.mkdir(exist_ok=True)


def without_sensitive(value):
    if isinstance(value, dict):
        return {k: without_sensitive(v) for k, v in value.items()
                if not k.startswith('sensitive_') and k not in ('intent_groups', 'intent_counts_by_hash')}
    if isinstance(value, list):
        return [without_sensitive(v) for v in value]
    return value


class ParserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=BASE)
        self.home = Path(self.tmp.name)
        self.p = parse.Parser(self.home, 'test')

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, rows):
        p = self.home / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        return p

    def claude(self, stamp='2026-02-03T01:00:00Z', **kw):
        return {'timestamp': stamp, 'sessionId': 'session-a', 'cwd': '/private/project-a', **kw}

    def test_topic_dictionary_covers_all_categories_and_multilabel(self):
        examples = {
            'code': '버그를 디버깅하고 테스트를 실행해',
            'ui_design': '레이아웃과 폰트와 버튼을 디자인해',
            'motion_media_game': '게임의 애니메이션 모션과 3D를 바꿔',
            'writing_docs': '보고서를 번역하고 문장을 윤문해',
            'research': '뉴스를 검색하고 출처를 조사해',
            'life_finance': '여행 호텔과 항공 예약을 도와줘',
            'culture_content': '음악 앨범과 영화 추천',
            'learning': '시험 공부와 수학 개념 설명해',
            'counseling': '인간관계 고민 때문에 걱정돼 조언해줘',
            'agent_ops': '에이전트 세션 모델 설정과 토큰 사용량',
            'other': '응 계속해',
        }
        for expected, text in examples.items():
            self.assertEqual(parse.primary_topic(parse.topic_scores(text)), expected, expected)
        scores = parse.topic_scores('버튼 디자인 코드 구현하고 테스트해')
        self.assertGreater(scores['ui_design'], 0)
        self.assertGreater(scores['code'], 0)
        self.assertEqual(parse.primary_topic(parse.topic_scores('classical recode testingground')), 'other')

    def test_emotion_presence_variants_negation_and_quoted_code(self):
        signals = parse.emotion_signals('아니 왜 안 돼 다시 해 제발!!! 씨1발 ㅅㅂ w.t.f f*ck')
        self.assertTrue(signals['frustration'])
        self.assertTrue(signals['profanity'])
        self.assertFalse(signals['satisfaction'])
        self.assertFalse(parse.emotion_signals('개발 시작 시발점 개념 설명')['profanity'])
        self.assertFalse(parse.emotion_signals('아니면 다른 방법으로 부탁해')['frustration'])
        self.assertTrue(parse.emotion_signals('아아아아')['frustration'])
        for text in ('고마워 감사합니다 thanks', '미안 sorry'):
            self.assertFalse(parse.emotion_signals(text)['satisfaction'])
        self.assertTrue(parse.emotion_signals('좋아 완벽해 nice perfect great')['satisfaction'])
        self.assertFalse(parse.emotion_signals('안 좋아 완벽하지 않아 not great')['satisfaction'])
        self.assertFalse(any(parse.emotion_signals('```\nfuck wrong perfect\n```\n> 씨발 좋아\n일반 문의').values()))

    def test_classification_aggregate_context_dates_and_privacy(self):
        s = self.p.session('codex', 'synthetic-topic', '/p/sample', 'interactive')
        t = parse.stamp('2026-02-03T16:00:00Z')  # KST next day, 01:00
        texts = ['레이아웃 버튼 디자인 좋아 고마워', '응 계속해', '왜 안 돼 씨발 씨발', '미안 sorry']
        for text in texts:
            self.p.message(s, t)
            self.p.prompt(s, t, text, 'codex_interactive')
        self.p.call(s, 'apply_patch', {'input': '*** Update File: /private/a.css\n'})
        out = self.p.finalize()
        topics, emotions = out['topics'], out['emotions']
        self.assertEqual(topics['prompt_count'], 4)
        self.assertEqual(topics['session_count'], 1)
        self.assertEqual(topics['categories']['ui_design']['session_count'], 1)
        self.assertEqual(sum(z['primary_prompt_count'] for z in topics['categories'].values()), 4)
        self.assertEqual(topics['quality']['sample_count'], 4)
        self.assertEqual(emotions['signals']['profanity']['prompt_count'], 1)
        self.assertEqual(emotions['signals']['profanity']['hourly'], {'1': 1})
        self.assertEqual(emotions['signals']['satisfaction']['monthly_ratio'], {'2026-02': .25})
        self.assertEqual(emotions['most_frustrated_day'], {'date': '2026-02-04', 'prompt_count': 1})
        serialized = json.dumps({'topics': topics, 'emotions': emotions}, ensure_ascii=False)
        for text in texts + ['/private/a.css']:
            self.assertNotIn(text, serialized)
        self.assertEqual(self.p.classification_extensions[s['id']]['.css'], 1)

    def test_human_scope_history_supplement_and_session_join(self):
        rows = [self.claude(type='user', uuid='human', message={'content': '디자인 버튼'}),
                self.claude(type='user', uuid='side', isSidechain=True, message={'content': '영화 음악'}),
                self.claude(type='user', uuid='sdk', promptSource='sdk', message={'content': '여행 호텔'})]
        self.write('.claude/projects/a/a.jsonl', rows)
        self.write('.claude/history.jsonl', [
            {'timestamp': '2026-02-03T01:00:00Z', 'sessionId': 'session-a', 'project': '/private/project-a', 'display': '디자인 버튼'},
            {'timestamp': '2026-02-03T01:01:00Z', 'sessionId': 'session-a', 'project': '/private/project-a', 'display': '좋아'},
            {'timestamp': '2026-02-04T01:00:00Z', 'project': '/p/history', 'display': '영화 음악'}])
        self.p.parse_claude()
        self.p.parse_history('claude')
        out = self.p.finalize()
        self.assertEqual(out['topics']['prompt_count'], 3)
        self.assertEqual(out['topics']['session_count'], 2)
        self.assertEqual(out['topics']['prompt_count'], out['habits']['combined']['prompt_count'])
        self.assertEqual(out['history_inputs']['claude']['habits_overlap_excluded'], 1)
        self.assertEqual(out['topics']['categories']['life_finance']['prompt_count'], 0)

    def test_codex_exec_subagent_and_instructions_excluded(self):
        for kind in ('cli', 'exec', {'subagent': {'parent_thread_id': 'parent'}}):
            tag = 'cli' if kind == 'cli' else 'exec' if kind == 'exec' else 'subagent'
            self.write('.codex/sessions/rollout-' + tag + '.jsonl', [
                {'timestamp': '2026-02-03T01:00:00Z', 'type': 'session_meta', 'payload': {'source': kind}},
                {'timestamp': '2026-02-03T01:01:00Z', 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': '코드 테스트'}},
                {'timestamp': '2026-02-03T01:02:00Z', 'type': 'response_item', 'payload': {'type': 'message', 'role': 'user', 'content': '# AGENTS.md instructions\n코드 테스트'}}])
        self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['topics']['prompt_count'], 1)
        self.assertEqual(out['emotions']['prompt_count'], 1)

    def test_agy_grok_goose_human_prompt_ingestion(self):
        self.write('.gemini/antigravity-cli/brain/s/.system_generated/logs/transcript.jsonl', [
            {'step_index': 1, 'created_at': '2026-03-01T00:00:00Z', 'type': 'USER_INPUT', 'content': '영상 모션 좋아'}])
        self.write('.config/goose/sessions/s.jsonl', [
            {'timestamp': '2026-03-01T00:00:00Z', 'role': 'user', 'content': [{'Text': {'text': '여행 호텔 고마워'}}]}])
        summary = self.home / '.grok/sessions/s/summary.json'
        summary.parent.mkdir(parents=True)
        summary.write_text(json.dumps({'info': {'id': 'grok-s'}}))
        self.write('.grok/sessions/s/updates.jsonl', [
            {'timestamp': '2026-03-01T00:00:00Z', 'params': {'_meta': {'eventId': 'event-a'}, 'update': {
                'sessionUpdate': 'user_message_chunk', 'content': {'text': '음악 영화 미안'}}}}])
        self.p.parse_agy()
        self.p.parse_grok()
        self.p.parse_goose()
        out = self.p.finalize()
        self.assertEqual(out['topics']['by_tool'], {'agy': 1, 'grok': 1, 'goose': 1})
        self.assertEqual(out['habits']['combined']['prompt_count'], 3)
        self.assertEqual(out['emotions']['signals']['satisfaction']['by_tool'], {'agy': 1})
        self.assertEqual(out['emotions']['signals']['gratitude']['by_tool'], {'goose': 1})
        self.assertEqual(out['emotions']['signals']['apology']['by_tool'], {'grok': 1})
        self.assertTrue(out['validation']['all_passed'])

    def test_claude_global_dedup_and_split_tools(self):
        def response(output, block, uid):
            return self.claude(type='assistant', uuid=uid, requestId='request-a', message={
                'id': 'response-a', 'model': 'fake-model',
                'usage': {'input_tokens': 10, 'output_tokens': output,
                          'cache_creation_input_tokens': 30, 'cache_read_input_tokens': 40},
                'content': [block]})
        one = response(2, {'type': 'tool_use', 'id': 'call-1', 'name': 'Bash',
                           'input': {'command': 'python3 private_argument.py'}}, 'u1')
        two = response(8, {'type': 'tool_use', 'id': 'call-2', 'name': 'Edit',
                           'input': {'file_path': '/private/project-a/secret.py'}}, 'u2')
        user = self.claude(type='user', uuid='user-1', message={'content': '가짜 테스트 부탁'})
        self.write('.claude/projects/a/one.jsonl', [one, two, user])
        self.write('.claude/projects/b/copied.jsonl', [one, two, user])
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.parse_claude()
        out = self.p.finalize()
        self.assertEqual(out['totals']['tokens'], {'input_noncache': 10, 'output': 8,
                         'cache_write': 30, 'cache_read': 40, 'reasoning': 0})
        self.assertEqual(out['totals']['responses'], 1)
        self.assertEqual(out['totals']['prompts'], 1)
        self.assertEqual(out['tool_calls']['claude']['names'], {'Bash': 1, 'Edit': 1})
        self.assertEqual(out['tool_calls']['claude']['command_first_words'], {'python3': 1})
        self.assertEqual(out['tool_calls']['claude']['unique_edited_files'], 1)
        self.assertEqual(out['coverage']['claude_projects']['deduplicated_lines'], 4)
        serialized = json.dumps(without_sensitive(out), ensure_ascii=False)
        for secret in ('가짜 테스트 부탁', 'private_argument.py', 'secret.py', '/private/project-a'):
            self.assertNotIn(secret, serialized)
        self.assertTrue(out['validation']['all_passed'])

    def test_codex_cumulative_difference_model_cache_and_prompt_mirror(self):
        def row(typ, p, minute):
            return {'timestamp': f'2026-02-03T01:{minute:02}:00Z', 'type': typ, 'payload': p}
        def usage(inp, cached, output):
            return {'type': 'token_count', 'info': {'total_token_usage': {
                'input_tokens': inp, 'cached_input_tokens': cached, 'output_tokens': output,
                'reasoning_output_tokens': output // 2, 'total_tokens': inp + output}}}
        rows = [row('session_meta', {'id': 's', 'cwd': '/p/demo', 'source': 'cli'}, 0),
                row('turn_context', {'model': 'model-a'}, 0),
                row('event_msg', {'type': 'user_message', 'message': '가짜 프롬프트'}, 1),
                row('response_item', {'type': 'message', 'role': 'user', 'content': [
                    {'type': 'input_text', 'text': '가짜 프롬프트'}]}, 1),
                row('event_msg', usage(100, 40, 10), 2),
                row('event_msg', usage(100, 40, 10), 3),
                row('turn_context', {'model': 'model-b'}, 4),
                row('event_msg', usage(250, 140, 30), 5)]
        self.write('.codex/sessions/2026/02/03/rollout-test.jsonl', rows)
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['totals']['tokens'], {'input_noncache': 110, 'cache_read': 140,
                          'output': 30, 'cache_write': 0, 'reasoning': 15})
        self.assertEqual(out['tools']['codex']['models']['model-a']['tokens']['input_noncache'], 60)
        self.assertEqual(out['tools']['codex']['models']['model-b']['tokens']['input_noncache'], 50)
        self.assertEqual(out['totals']['prompts'], 1)
        self.assertEqual(out['habits']['combined']['prompt_count'], 1)
        self.assertEqual(out['sessions'][0]['reported_last_total_tokens'], 280)
        self.assertTrue(out['validation']['all_passed'])

    def test_cumulative_reset(self):
        self.assertEqual(parse.cumulative_delta({'input_tokens': 7, 'output_tokens': 3},
                                               {'input_tokens': 100, 'output_tokens': 20}),
                         {'input_tokens': 7, 'output_tokens': 3})
        self.assertEqual(parse.cumulative_delta({'input_tokens': 7}, {'input_tokens': 7}), {'input_tokens': 0})
        # Inconsistent cache counters must not silently inflate billable input.
        signed = parse.tokens({'input_tokens': 10, 'cached_input_tokens': 30}, 'codex')
        self.assertEqual(signed['input_noncache'], -20)
        self.assertEqual(signed['input_noncache'] + signed['cache_read'], 10)

    def test_codex_last_usage_over_oscillating_totals(self):
        def row(total, last, minute):
            info = {'total_token_usage': total}
            if last is not None:
                info['last_token_usage'] = last
            return {'timestamp': f'2026-04-16T01:{minute:02}:00Z',
                    'type': 'event_msg', 'payload': {'type': 'token_count', 'info': info}}
        def u(i, c, o):
            return {'input_tokens': i, 'cached_input_tokens': c,
                    'output_tokens': o, 'total_tokens': i + o}
        rows = [{'timestamp': '2026-04-16T01:00:00Z', 'type': 'session_meta',
                 'payload': {'id': 'oscillating', 'source': 'cli'}}]
        rows += [row(u(10000, 8000, 100), u(100, 80, 10), 1),
                 row(u(10000, 8000, 100), u(100, 80, 10), 2),
                 row(u(6000, 4000, 60), u(200, 150, 20), 3),
                 row(u(11000, 9000, 110), u(300, 250, 30), 4),
                 row(u(5000, 3000, 50), None, 5),
                 row(u(5100, 3050, 60), None, 6)]
        self.write('.codex/sessions/rollout-test.jsonl', rows)
        self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['totals']['tokens'], dict(input_noncache=170,
            cache_read=530, output=70, cache_write=0, reasoning=0))
        c = out['codex_usage_comparison'][0]
        self.assertEqual(c['event_counts']['consecutive_snapshot_duplicates'], 1)
        self.assertEqual(c['event_counts']['last_usage_events'], 3)
        self.assertEqual(c['event_counts']['total_fallback_events'], 2)
        self.assertGreater(c['legacy_reset']['cache_read'], c['selected']['cache_read'])
        self.assertTrue(out['validation']['all_passed'])
        self.assertEqual(len(out['counter_anomalies']), 2)

    def test_total_decrease_zero_and_near_zero_reset(self):
        self.assertEqual(parse.cumulative_delta({'input_tokens': 600000, 'output_tokens': 30},
            {'input_tokens': 1000000, 'output_tokens': 50}),
            {'input_tokens': 0, 'output_tokens': 0})
        self.assertEqual(parse.cumulative_delta({'input_tokens': 7, 'output_tokens': 3},
            {'input_tokens': 1000000, 'output_tokens': 50}),
            {'input_tokens': 7, 'output_tokens': 3})

    def test_codex_filename_uuid_distinguishes_inherited_metadata(self):
        ids = ['00000000-0000-4000-8000-000000000001',
               '00000000-0000-4000-8000-000000000002']
        for uid in ids:
            self.write('.codex/sessions/rollout-' + uid + '.jsonl', [
                {'timestamp': '2026-04-16T01:00:00Z', 'type': 'session_meta',
                 'payload': {'id': 'inherited-parent', 'session_id': 'inherited-parent'}},
                {'timestamp': '2026-04-16T01:01:00Z', 'type': 'event_msg',
                 'payload': {'type': 'token_count', 'info': {
                     'last_token_usage': {'input_tokens': 10, 'output_tokens': 2}}}}])
        self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['totals']['sessions'], 2)
        self.assertEqual(out['totals']['tokens']['input_noncache'], 20)
        self.assertEqual(len({s['canonical_session_id'] for s in out['sessions']}), 2)

    def test_period_kst_boundaries_and_broken_lines(self):
        p = self.write('.claude/history.jsonl', [
            {'timestamp': 1767193199000, 'display': '제외 테스트', 'project': '/p/a'},
            {'timestamp': 1767193200000, 'display': '포함 테스트', 'project': '/p/a'}])
        with p.open('ab') as f:
            f.write(b'broken-json\n\xff\n')
        self.p.parse_history('claude')
        self.assertEqual(self.p.histories['claude']['count'], 1)
        self.assertEqual(self.p.coverage['claude_history']['broken_lines'], 2)
        self.assertEqual(self.p.histories['claude']['daily'], {'2026-01-01': 1})
        old_end = parse.END
        parse.END = parse.D.datetime(2026, 11, 30, tzinfo=parse.TZ)  # --end 2026-11-29 와 같은 경계
        self.addCleanup(setattr, parse, 'END', old_end)
        self.assertTrue(parse.in_period(parse.stamp('2026-11-29T14:59:59Z')))
        self.assertFalse(parse.in_period(parse.stamp('2026-11-29T15:00:00Z')))

    def test_agy_noncache_and_duplicate_full(self):
        r = {'step_index': 1, 'created_at': '2026-03-01T00:00:00Z', 'type': 'PLANNER_RESPONSE',
             'model': 'gemini-fake', 'input_tokens': 20, 'cache_read_tokens': 1000, 'output_tokens': 5}
        root = '.gemini/antigravity-cli/brain/session/.system_generated/logs/'
        self.write(root + 'transcript.jsonl', [r])
        self.write(root + 'transcript_full.jsonl', [r])
        self.p.parse_agy()
        out = self.p.finalize()
        self.assertEqual(out['totals']['tokens']['input_noncache'], 20)
        self.assertEqual(out['totals']['tokens']['cache_read'], 1000)
        self.assertEqual(out['totals']['responses'], 1)
        self.assertEqual(out['coverage']['agy_transcripts']['deduplicated_lines'], 1)

    def test_absent_sources(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.p.parse_claude()
            self.p.parse_codex()
            self.p.parse_agy()
            self.p.parse_grok()
            self.p.parse_goose()
        out = self.p.finalize()
        self.assertTrue(all(v['status'] == '없음' for v in out['coverage'].values()))
        self.assertTrue(out['validation']['all_passed'])

    def test_sensitive_file_filter(self):
        for n in ('auth.json', '.credentials.json', 'credentials-backup.json', 'my-token.jsonl',
                  'oauth-cache.json', 'google_accounts.json', 'a.key', 'a.pem', '.env'):
            self.assertTrue(parse.blocked(Path(n)), n)

    def test_agy_db_generation_reference_is_not_step_index(self):
        def vi(v):
            out = bytearray()
            while v > 127:
                out.append((v & 127) | 128)
                v >>= 7
            return bytes(out + bytes([v]))
        def field(k, v):
            return vi(k << 3) + vi(v) if isinstance(v, int) else vi(k << 3 | 2) + vi(len(v)) + v
        db = self.home / '.gemini/antigravity-cli/conversations/session.db'
        db.parent.mkdir(parents=True)
        conn = sqlite3.connect(db)
        conn.execute('create table gen_metadata(idx integer, data blob)')
        conn.execute('create table steps(idx integer, metadata blob)')
        usage = field(2, 30) + field(3, 10)
        conn.execute('insert into gen_metadata values(?,?)', (2, field(1,
            field(19, b'gemini-fake') + field(4, usage))))
        conn.execute('insert into steps values(?,?)', (9,
            field(20, field(3, 2)) + field(9, usage)))
        conn.commit()
        conn.close()
        self.p.coverage_for('agy_databases', '.gemini/antigravity-cli/conversations')
        self.assertEqual(self.p.agy_db_models('session'), {9: 'gemini-fake'})
        self.assertTrue(db.exists())



    def test_extra_anger_union_immediate_models_previous_turn_and_sidechains(self):
        def row(minute, **kw):
            return self.claude(stamp=f'2026-02-03T15:{minute:02}:00Z', **kw)
        def ai(minute, model, key, names=(), **kw):
            return row(minute, type='assistant', uuid=key, message={
                'id': key, 'model': model, 'content': [
                    {'type': 'tool_use', 'id': key+str(i), 'name': n, 'input': {}}
                    for i,n in enumerate(names)]}, **kw)
        rows = [row(0, type='user', uuid='p1', message={'content': '시작해줘'}),
                ai(1,'model-a','a1',('Read','Bash','Bash')),
                ai(2,'model-a','a2',('Edit',)),
                row(3,type='user',uuid='p2',message={'content':'왜 안 돼 씨발 씨발'}),
                ai(4,'side-model','side',('SecretTool',),isSidechain=True),
                ai(5,'model-b','a3'),
                row(6,type='user',uuid='p3',message={'content':'씨발'}),
                row(7,type='user',uuid='side-p',isSidechain=True,message={'content':'씨발'}),
                ai(8,'model-c','a4'),
                row(9,type='user',uuid='p4',message={'content':'왜 안 돼'})]
        self.write('.claude/projects/a/one.jsonl', rows)
        self.write('.claude/projects/b/copy.jsonl', rows)
        self.p.parse_claude()
        out = self.p.finalize()['extra']
        a = out['anger']
        self.assertEqual((a['prompt_count'],a['anger_count'],a['anger_ratio']), (4,3,.75))
        self.assertEqual(a['by_model']['model-b'], {'prompt_count':1,'anger_count':1,'anger_ratio':1})
        self.assertEqual(a['by_model']['model-c']['anger_count'],1)
        self.assertEqual(a['by_model']['unknown(claude)']['anger_count'],1)
        self.assertNotIn('side-model',a['by_model'])
        self.assertEqual(a['previous_ai_tools'], {'Read':1,'Bash':1,'Edit':1})
        self.assertEqual(a['daily']['2026-02-04']['anger_count'],3)
        self.assertEqual(a['most_angry_hour']['hour'],'0')
        self.assertEqual(a['most_angry_weekday']['weekday'],'2')
        self.assertEqual(len(a['hourly']),24)
        self.assertEqual(len(a['weekday']),7)

    def test_extra_codex_fallback_order_mirrors_and_changed_response_model(self):
        def row(typ, payload, minute):
            return {'timestamp':f'2026-03-01T00:{minute:02}:00Z','type':typ,'payload':payload}
        def user(text):
            return {'type':'message','role':'user','content':text}
        rows=[row('session_meta',{'source':'cli'},0),
              row('turn_context',{'model':'old-model'},0),
              row('response_item',user('시작해줘'),1),
              row('response_item',{'type':'function_call','name':'exec_command','call_id':'c','arguments':'{}'},2),
              row('event_msg',{'type':'user_message','message':'왜 안 돼 씨발'},3),
              row('response_item',user('왜 안 돼 씨발'),3),
              row('turn_context',{'model':'new-model'},4),
              row('response_item',{'type':'message','role':'assistant','content':'답변'},5),
              row('response_item',user('짜증나'),6),
              row('response_item',{'type':'message','role':'assistant','content':'답변2'},6)]
        self.write('.codex/sessions/rollout-cli.jsonl',rows)
        self.p.parse_codex()
        out=self.p.finalize()['extra']
        self.assertEqual(out['anger']['prompt_count'],3)
        self.assertEqual(out['anger']['by_model']['new-model']['anger_count'],2)
        self.assertEqual(out['anger']['previous_ai_tools'],{'exec_command':1})
        self.assertEqual(out['monthly_prompt_lengths']['2026-03']['median_chars'],4)

    def test_extra_first_last_redaction_lengths_and_no_raw_elsewhere(self):
        s=self.p.session('codex','redact','/p/synthetic','interactive')
        text='주소를 확인해 https://example.com/this-is-a-very-long-private-path 이후숨김'
        first=parse.stamp('2025-12-31T15:00:00Z')
        last=parse.stamp('2026-11-29T14:59:59Z')
        for t,txt in [(last,'메일을 확인해 user@example.net 12345 C:\\secret\\data'),(first,text)]:
            self.p.message(s,t)
            self.p.prompt(s,t,txt,'codex_interactive')
        result=self.p.finalize()
        out=result['extra']
        self.assertEqual(out['first_last_prompts']['first']['date'],'2026-01-01')
        self.assertEqual(out['first_last_prompts']['last']['time'],'23:59:59')
        self.assertEqual(out['sensitive_first_last']['first'],'주소를 확인해 [가림]')
        self.assertNotIn('이후숨김',out['sensitive_first_last']['first'])
        snippet=extra_stats.excerpt('줄바꿈\n/Users/secret/a user@example.net 123456789')
        for private in ['/Users/secret','user@example','123456789','\n']:
            self.assertNotIn(private,snippet)
        self.assertTrue(all(len(v)<=30 for v in out['sensitive_first_last'].values()))
        self.assertNotIn(text,json.dumps(without_sensitive(result),ensure_ascii=False))
        self.assertEqual(out['monthly_prompt_lengths']['2026-01']['mean_chars'],len(text))

    def test_extra_phrase_normalization_filters_bounds_and_slashes(self):
        s=self.p.session('codex','phrases','/p/synthetic','interactive')
        t=parse.stamp('2026-04-01T00:00:00Z')
        variants=['  HeLLo   WORLD!!!  ','hello world.','HELLO WORLD?','ㅇㅇ','ㅇㅇ!',' ㅇㅇ ']
        rejected=['/Users/name/file','https://example.org','x@example.org','번호 123456',
                  'const x = 1','print(x)','```hi```','src/main.py','a'*41,'응','/compact private-argument','/tmp/']
        for text in variants + rejected*3 + ['/compact']*4:
            self.p.message(s,t)
            self.p.prompt(s,t,text,'codex_interactive')
        out=self.p.finalize()['extra']
        self.assertEqual(out['sensitive_top_phrases'],[{'phrase':'hello world','count':3},{'phrase':'ㅇㅇ','count':3}])
        self.assertEqual(out['top_slash_commands'],[{'command':'/compact','count':4}])
        numeric=json.dumps(without_sensitive(out),ensure_ascii=False)
        self.assertNotIn('hello world',numeric)
        self.assertNotIn('private-argument',json.dumps(out))
        self.assertTrue(all(extra_stats.extra_checks(out).values()))

    def test_extra_snippet_partial_addresses_and_phrase_code_filters(self):
        self.assertEqual(extra_stats.excerpt('  첫 줄\n두 번째 줄  '), '  첫 줄 두 번째 줄  ')
        self.assertEqual(extra_stats.excerpt('가'*29+'123456'), '가'*29)
        self.assertEqual(len(extra_stats.excerpt('1 '+ '가'*40)), 30)
        for text in ['a'*50+'@example.xyz', '/private/'+'q'*100, 'https://private.example/'+ 'z'*100,
                     'C:\\private\\secret', '\\\\private\\secret', 'www.example.xyz/private']:
            self.assertEqual(extra_stats.excerpt(text),'[가림]')
        for text in ['x + y','foo: bar','echo secret','git status','data[0]','/foo123456','/tmp']:
            self.assertIsNone(extra_stats.phrase_candidate(text),text)
        hist={'2026-01':{'2':1,'6':1,'9':2}}
        self.assertEqual(extra_stats.monthly_lengths(hist)['2026-01']['median_chars'],7.5)

    def test_phrase_groups_endings_ack_boundaries_counts_and_original_representative(self):
        variants = ['진행', '진행해', '진행해줘', '응 진행', '응 진행해', '좋아 진행해',
                    'ㅇㅇ 진행', '네 넵 오케이 진행해 줘요', '그래 진행하자', '오 진행해봐',
                    '진행고', '진행요']
        for text in variants:
            self.assertEqual(extra_stats.phrase_group_key(extra_stats.normalize_phrase(text)), '진행', text)
        for text in ['응답해', '네트워크 수정해', '그래프 생성해', '오류 수정해', '참고', '보고']:
            core = extra_stats.phrase_group_key(text)
            self.assertTrue(core.startswith(text[:2]), text)
        self.assertNotEqual(extra_stats.phrase_group_key('안 진행해'), '진행')
        self.assertNotEqual(extra_stats.phrase_group_key('진행하지 말고'), '진행')
        s = self.p.session('codex', 'groups', '/p/synthetic', 'interactive')
        for text in variants + ['진행해'] * 3 + ['계속해'] * 2:
            t = parse.stamp('2026-04-01T00:00:00Z')
            self.p.message(s, t)
            self.p.prompt(s, t, text, 'codex_interactive')
        out = self.p.finalize()['extra']
        self.assertEqual(out['sensitive_top_phrase_groups'], [
            {'phrase': '진행해', 'count': len(variants) + 3, 'variant_count': len(variants)}])
        self.assertEqual(out['sensitive_top_phrases'], [{'phrase': '진행해', 'count': 4}])
        self.assertEqual(sum(sum(v.values()) for v in out['phrase_group_counts_by_hash'].values()), len(variants) + 5)
        serialized = json.dumps(without_sensitive(out), ensure_ascii=False)
        for text in variants:
            self.assertNotIn(text, serialized)
        self.assertTrue(all(extra_stats.extra_checks(out).values()))

    def test_phrase_group_preserves_original_spelling_and_limits_top_twenty(self):
        s = self.p.session('codex', 'group-original', '/p/synthetic', 'interactive')
        texts = ['HELLO world!'] * 4 + ['hello world'] * 3
        texts += [f'후보 {i:02}' for i in range(35)] * 3
        for text in texts:
            t = parse.stamp('2026-04-01T00:00:00Z')
            self.p.message(s, t)
            self.p.prompt(s, t, text, 'codex_interactive')
        out = self.p.finalize()['extra']
        self.assertEqual(len(out['sensitive_top_phrase_groups']), 20)
        self.assertEqual(out['sensitive_top_phrase_groups'][0],
                         {'phrase': 'HELLO world!', 'count': 7, 'variant_count': 2})
        self.assertEqual(len(out['sensitive_top_phrases']), 30)
        self.assertTrue(all(extra_stats.extra_checks(out).values()))

    def test_spoken_endpoints_skip_slashes_ack_redacted_and_short_visible_text(self):
        s = self.p.session('codex', 'spoken', '/p/synthetic', 'interactive')
        texts = ['/compact secret-argument', '응', '오케이 좋아', '네네네네네',
                 'https://private.example/secret', 'abcd 123456', '가 나 다 라', '!!!!!!!!!',
                 '처음 하는 요청', '마지막으로 검토해', '/clear', '좋아', '메일 user@example.org']
        base = parse.stamp('2026-04-01T00:00:00Z')
        # Ingestion order must not decide chronological endpoints or first slash.
        for i in reversed(range(len(texts))):
            t = base + D.timedelta(minutes=i)
            self.p.message(s, t)
            self.p.prompt(s, t, texts[i], 'codex_interactive')
        out = self.p.finalize()['extra']
        self.assertEqual(out['sensitive_first_last'], {'first': texts[8], 'last': texts[9]})
        self.assertEqual(out['first_last_prompts']['first']['timestamp'], (base + D.timedelta(minutes=8)).isoformat())
        self.assertEqual(out['first_slash_command'], '/compact')
        self.assertEqual(out['first_slash_command_timestamp'], base.isoformat())
        self.assertNotIn('secret-argument', json.dumps(out))
        self.assertEqual(out['anger']['prompt_count'], len(texts))
        self.assertIsNotNone(extra_stats.spoken_excerpt('가나다라마 123456'))
        self.assertIsNone(extra_stats.spoken_excerpt('가나다라 123456'))
        self.assertIsNone(extra_stats.spoken_excerpt('/not-a-command/path 말로 하는 요청'))
        self.assertIsNone(extra_stats.slash_command('/Users/private'))
        self.assertTrue(all(extra_stats.extra_checks(out).values()))

    def test_empty_spoken_endpoints_and_first_slash_without_arguments(self):
        s = self.p.session('codex', 'no-spoken', '/p/synthetic', 'interactive')
        for text in ['/compact private', '응', 'https://private.example/secret']:
            t = parse.stamp('2026-04-01T00:00:00Z')
            self.p.message(s, t)
            self.p.prompt(s, t, text, 'codex_interactive')
        out = self.p.finalize()['extra']
        self.assertEqual(out['first_last_prompts'], {'first': None, 'last': None})
        self.assertEqual(out['sensitive_first_last'], {})
        self.assertEqual(out['first_slash_command'], '/compact')

    def test_automated_inputs_excluded_from_claude_history_and_codex_aggregates(self):
        automated = ['<task-notification>', '<USER_REQUEST>', '<cross-session-message from="a">',
                     '<agent-message from="b">', '<teammate-message teammate_id="c">', '[relay]', '[relay·no-reply]']
        parse.set_automated_prefixes(['[relay]', '[relay·'])
        self.addCleanup(parse.set_automated_prefixes)
        texts = ['사람이 쓴 요청을 처리해'] + [' \n' + tag + ' 진행해' for tag in automated] * 3
        self.write('.claude/projects/a/one.jsonl', [self.claude(type='user', uuid=str(i), message={'content': text})
                                                  for i, text in enumerate(texts)])
        self.write('.claude/history.jsonl', [{'timestamp': '2026-02-03T01:00:00Z', 'sessionId': 'session-a', 'display': text}
                                             for text in texts])
        rows = [{'timestamp': '2026-02-03T01:00:00Z', 'type': 'session_meta', 'payload': {'source': 'cli'}}]
        for i, text in enumerate(texts):
            rows += [{'timestamp': '2026-02-03T01:00:00Z', 'ordinal': i, 'type': 'event_msg',
                      'payload': {'type': 'user_message', 'message': text}},
                     {'timestamp': '2026-02-03T01:00:00Z', 'type': 'response_item',
                      'payload': {'type': 'message', 'role': 'user', 'content': text}}]
        self.write('.codex/sessions/rollout-cli.jsonl', rows)
        self.p.parse_claude()
        self.p.parse_history('claude')
        self.p.parse_codex()
        out = self.p.finalize()
        self.assertEqual(out['habits']['combined']['prompt_count'], 2)
        self.assertEqual(out['extra']['anger']['prompt_count'], 2)
        self.assertEqual(out['topics']['prompt_count'], 2)
        self.assertEqual(out['totals']['prompts'], 2)
        self.assertEqual(out['extra']['sensitive_top_phrases'], [])
        self.assertEqual(out['extra']['sensitive_top_phrase_groups'], [])

    def test_extra_agent_types_dates_projects_and_delegated_history_exclusion(self):
        rows=[self.claude(type='assistant',uuid='a',message={'id':'a','model':'claude-test','content':[
            {'type':'tool_use','id':'task1','name':'Task','input':{'subagent_type':'Explore'}},
            {'type':'tool_use','id':'task2','name':'Agent','input':{'subagent_type':'Explore'}}]}),
            self.claude(type='user',uuid='sdk',promptSource='sdk',message={'content':'위임문구'})]
        self.write('.claude/projects/a/one.jsonl',rows)
        self.write('.claude/projects/b/copy.jsonl',rows)
        self.write('.claude/history.jsonl',[{'timestamp':'2026-02-03T01:00:00Z','sessionId':'session-a','display':'위임문구'}])
        self.p.parse_claude()
        self.p.parse_history('claude')
        out=self.p.finalize()
        z=out['extra']['claude_agent_types']['claude:Explore']
        self.assertEqual(z['call_count'],2)
        self.assertEqual(z['first_date'],'2026-02-03')
        self.assertEqual(z['by_project'],{'project-a':2})
        self.assertEqual(out['extra']['anger']['prompt_count'],0)
        self.assertEqual(out['history_inputs']['claude']['delegated_history_excluded'],1)


class ExclusionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=BASE)
        self.home = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, path, rows):
        path = self.home / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(''.join(json.dumps(r) + '\n' for r in rows), encoding='utf-8')
        return path

    def run_sources(self, excluded=()):
        p = parse.Parser(self.home, 'test', excluded)
        with contextlib.redirect_stdout(io.StringIO()):
            for action in (p.parse_claude, lambda: p.parse_history('claude'), p.parse_codex,
                           lambda: p.parse_history('codex'), p.parse_agy, p.parse_grok, p.parse_goose):
                action()
        return p.finalize()

    def sources(self, tag, project, timestamp, uuid):
        text = '코드 테스트 고마워' if tag == 'keep' else '씨발 왜 안 돼 제외전용문구'
        claude = {'timestamp': timestamp, 'sessionId': tag, 'cwd': '/p/' + project}
        self.write(f'.claude/projects/{tag}/a.jsonl', [
            {**claude, 'type': 'user', 'uuid': tag + '-u', 'message': {'content': text}},
            {**claude, 'type': 'assistant', 'message': {'id': tag + '-a', 'model': 'claude-sonnet-4',
                'usage': {'input_tokens': 10, 'output_tokens': 3, 'cache_creation_input_tokens': 4,
                          'cache_read_input_tokens': 20},
                'content': [{'type': 'tool_use', 'id': tag + '-tool', 'name': 'Task',
                             'input': {'subagent_type': 'Explore'}}]}},
            {**claude, 'type': 'system', 'subtype': 'compact_boundary', 'uuid': tag + '-compact'}])
        # The first row has no cwd and another snapshot supplies it later.
        if tag != 'keep':
            self.write(f'.claude/projects/{tag}/0.jsonl', [
                {'timestamp': timestamp, 'sessionId': tag, 'type': 'user', 'uuid': tag + '-early',
                 'message': {'content': text}}])
        self.write(f'.codex/sessions/rollout-{tag}-{uuid}.jsonl', [
            {'timestamp': timestamp, 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': text}},
            {'timestamp': timestamp, 'type': 'session_meta', 'payload': {'source': 'cli', 'cwd': '/p/' + project,
                'id': 'inherited-id'}},
            {'timestamp': timestamp, 'type': 'turn_context', 'payload': {'model': 'gpt-5'}},
            {'timestamp': timestamp, 'type': 'event_msg', 'payload': {'type': 'user_message', 'message': text + ' 다시'}},
            {'timestamp': timestamp, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                'total_token_usage': {'input_tokens': 100, 'cached_input_tokens': 30, 'output_tokens': 10,
                                     'reasoning_output_tokens': 2, 'total_tokens': 110}}}},
            {'timestamp': timestamp, 'type': 'response_item', 'payload': {'type': 'function_call',
                'call_id': tag, 'name': 'exec_command', 'arguments': json.dumps({'cmd': 'python3 a.py'})}},
            {'timestamp': timestamp, 'type': 'compacted', 'payload': {}},
            {'timestamp': timestamp, 'type': 'event_msg', 'payload': {'type': 'turn_aborted'}}])
        self.write(f'.gemini/antigravity-cli/brain/{tag}/.system_generated/logs/transcript.jsonl', [
            {'created_at': timestamp, 'step_index': 1, 'type': 'USER_INPUT', 'content': text},
            {'created_at': timestamp, 'step_index': 2, 'type': 'PLANNER_RESPONSE', 'cwd': '/p/' + project,
             'model': 'gemini-2.5-pro', 'input_tokens': 10, 'output_tokens': 2, 'cache_read_tokens': 50,
             'tool_calls': [{'name': 'write_file', 'args': {'path': 'a.py'}}]}])
        summary = self.home / f'.grok/sessions/{tag}/summary.json'
        summary.parent.mkdir(parents=True, exist_ok=True)
        summary.write_text(json.dumps({'info': {'id': tag, 'cwd': '/p/' + project},
                                      'created_at': timestamp, 'updated_at': timestamp}))
        self.write(f'.grok/sessions/{tag}/updates.jsonl', [
            {'timestamp': timestamp, 'params': {'update': {'sessionUpdate': 'user_message_chunk',
                 'content': {'text': text}}}},
            {'timestamp': timestamp, 'params': {'update': {'sessionUpdate': 'turn_completed', 'usage': {
                 'modelUsage': {'grok-4': {'inputTokens': 5, 'outputTokens': 2, 'cachedReadTokens': 1}}}}}}])
        self.write(f'.config/goose/sessions/{tag}.jsonl', [
            {'timestamp': timestamp, 'role': 'user', 'content': [{'Text': {'text': text}}]},
            {'timestamp': timestamp, 'cwd': '/p/' + project, 'role': 'assistant', 'model': 'gpt-5'}])

    def test_all_aggregates_equal_reparse_without_excluded_sessions(self):
        keep_uuid = '11111111-1111-1111-1111-111111111111'
        drop_uuid = '22222222-2222-2222-2222-222222222222'
        self.sources('keep', 'PublicProject', '2026-02-03T01:00:00Z', keep_uuid)
        self.write('.claude/history.jsonl', [])
        self.write('.codex/history.jsonl', [])
        baseline = self.run_sources()
        self.sources('drop', 'todo', '2026-11-03T18:00:00Z', drop_uuid)
        self.write('.claude/history.jsonl', [
            {'timestamp': '2026-01-03T18:00:00Z', 'sessionId': 'drop', 'display': '제외전용문구'},
            {'timestamp': '2026-01-03T18:01:00Z', 'sessionId': 'history-only', 'project': '/p/todo', 'display': '제외전용문구'},
            {'timestamp': '2026-01-03T18:02:00Z', 'sessionId': 'history-only', 'display': '제외전용문구'},
            {'timestamp': '2026-01-03T18:03:00Z', 'project': '/p/todo', 'display': '제외전용문구'}])
        self.write('.codex/history.jsonl', [
            {'ts': '2026-01-03T18:00:00Z', 'session_id': drop_uuid, 'text': '제외전용문구'},
            {'ts': '2026-01-03T18:01:00Z', 'session_id': 'codex-history', 'project': '/p/todo', 'text': '제외전용문구'}])
        filtered = self.run_sources({'todo'})
        self.assertEqual(filtered['excluded'], {'sessions': 8})
        self.assertTrue(filtered['validation']['all_passed'])
        self.assertEqual(filtered['totals']['sessions'], 5)
        self.assertEqual(set(filtered['projects']), {'PublicProject', 'unknown'})
        # Every output aggregate is compared, including model cost inputs,
        # diagnostics, extra phrase hashes, topics, emotions and history.
        for key in baseline.keys() - {'coverage', 'elapsed_seconds', 'excluded'}:
            with self.subTest(aggregate=key):
                self.assertEqual(filtered[key], baseline[key])
        serialized = json.dumps(filtered, ensure_ascii=False)
        self.assertNotIn('제외전용문구', serialized)
        self.assertNotIn('"todo"', serialized)
        self.assertNotIn(parse.digest('claude:drop'), serialized)

    def test_exact_case_sensitive_basename_and_no_partial_or_truncated_match(self):
        long_name = 'x' * 161
        projects = ['todo', 'SunnyTodoList', 'TODO', 'todo-two', long_name, 'x' * 160]
        for i, project in enumerate(projects):
            self.write(f'.claude/projects/{i}/a.jsonl', [
                {'timestamp': '2026-02-03T01:00:00Z', 'sessionId': str(i),
                 'cwd': 'C:\\synthetic\\' + project + '\\', 'type': 'user', 'uuid': str(i),
                 'message': {'content': '코드 테스트'}}])
        out = self.run_sources({'todo', long_name})
        self.assertEqual(out['excluded'], {'sessions': 2})
        self.assertEqual(out['totals']['sessions'], 4)
        self.assertEqual(set(out['projects']), {'SunnyTodoList', 'TODO', 'todo-two', 'x' * 160})
        shorter = self.run_sources({'x' * 160})
        self.assertEqual(shorter['excluded'], {'sessions': 1})
        self.assertEqual(shorter['totals']['sessions'], 5)

    def test_history_project_excludes_whole_session_and_deduplicates_count(self):
        self.write('.claude/projects/a/a.jsonl', [
            {'timestamp': '2026-02-03T01:00:00Z', 'sessionId': 'a', 'type': 'user',
             'message': {'content': '디자인 버튼 씨발'}}])
        self.write('.claude/history.jsonl', [
            {'timestamp': '2026-02-03T01:00:00Z', 'sessionId': 'a', 'project': '/p/todo', 'display': '디자인 버튼 씨발'},
            {'timestamp': '2026-02-04T01:00:00Z', 'sessionId': 'a', 'display': '디자인 버튼 씨발'},
            {'timestamp': '2025-02-04T01:00:00Z', 'sessionId': 'old', 'project': '/p/todo', 'display': '옛 기록'}])
        out = self.run_sources({'todo'})
        self.assertEqual(out['excluded'], {'sessions': 1})
        self.assertEqual(out['totals']['sessions'], 0)
        self.assertEqual(out['topics']['prompt_count'], 0)
        self.assertEqual(out['history_inputs']['claude']['count'], 0)
        self.assertTrue(out['validation']['all_passed'])

    def test_anonymous_history_uses_exact_unsanitized_name_for_identity(self):
        self.write('.claude/history.jsonl', [
            {'timestamp': '2026-02-03T01:00:00Z', 'project': '/p/' + 'x' * 160, 'display': '제외 요청'},
            {'timestamp': '2026-02-03T01:01:00Z', 'project': '/p/' + 'x' * 161, 'display': '이 요청만 통계에 남겨 주세요'}])
        out = self.run_sources({'x' * 160})
        self.assertEqual(out['excluded'], {'sessions': 1})
        self.assertEqual(out['history_inputs']['claude']['count'], 1)
        self.assertEqual(out['topics']['prompt_count'], 1)
        self.assertEqual(out['extra']['sensitive_first_last']['first'], '이 요청만 통계에 남겨 주세요')

    def test_agy_discovery_follows_snapshot_and_chunk_selection(self):
        row = {'created_at': '2026-02-03T01:00:00Z', 'step_index': 1,
               'type': 'USER_INPUT', 'cwd': '/p/SunnyTodoList', 'content': '코드 테스트'}
        self.write('.gemini/antigravity-cli/brain/kept/.system_generated/logs/transcript.jsonl', [row])
        for folder in ('kept', 'excluded'):
            self.write(f'.gemini/antigravity-cli/brain/{folder}/.system_generated/logs/chunks/a.jsonl',
                       [{**row, 'cwd': '/p/todo'}])
        out = self.run_sources({'todo'})
        self.assertEqual(out['excluded'], {'sessions': 1})
        self.assertEqual(out['totals']['sessions'], 1)
        self.assertEqual(set(out['projects']), {'SunnyTodoList'})

    def test_codex_copies_share_exclusion_and_history_identity(self):
        uuid = '33333333-3333-3333-3333-333333333333'
        for folder, cwd in (('a', '/p/todo'), ('b', 'unknown')):
            self.write(f'.codex/sessions/{folder}/rollout-{uuid}.jsonl', [
                {'timestamp': '2026-02-03T01:00:00Z', 'type': 'session_meta',
                 'payload': {'source': 'cli', 'cwd': cwd}},
                {'timestamp': '2026-02-03T01:01:00Z', 'type': 'event_msg',
                 'payload': {'type': 'user_message', 'message': '코드 테스트'}}])
        self.write('.codex/history.jsonl', [
            {'ts': '2026-02-03T01:00:00Z', 'session_id': uuid, 'text': '코드 테스트'}])
        out = self.run_sources({'todo'})
        self.assertEqual(out['excluded'], {'sessions': 2})
        self.assertEqual(out['totals']['sessions'], 0)
        self.assertEqual(out['history_inputs']['codex']['count'], 0)
        self.assertTrue(out['validation']['all_passed'])

    def test_cli_repeated_flags_and_exclusions_comments(self):
        self.write('.claude/projects/a/a.jsonl', [
            {'timestamp': '2026-02-03T01:00:00Z', 'sessionId': label, 'cwd': '/p/' + label,
             'type': 'user', 'uuid': label, 'message': {'content': '코드 테스트'}}
            for label in ('todo', 'two', 'three', 'PublicProject')])
        path = self.home / 'exclusions.txt'
        path.write_text('\ufeff# comment\n\n todo # inline comment\n todo\n missing\n', encoding='utf-8')
        self.assertEqual(parse.load_exclusions(['two', 'three'], path), {'todo', 'two', 'three', 'missing'})
        out = self.home / 'result.json'
        result = subprocess.run([sys.executable, str(Path(parse.__file__)), '--home', str(self.home),
            '--device', 'test', '--exclude-project', 'two', '--exclude-project', 'three',
            '--exclusions', str(path), '--out', str(out)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(out.read_text())['test']
        self.assertEqual(data['excluded'], {'sessions': 3})
        self.assertEqual(set(data['projects']), {'PublicProject'})
        self.assertNotIn('"todo"', result.stdout + result.stderr)


class AutomatedInputTests(unittest.TestCase):
    def test_agent_inputs_are_not_human(self):
        self.assertTrue(parse.human_text('[relay] 요청'))
        parse.set_automated_prefixes(['[relay]', '[relay·'])
        self.addCleanup(parse.set_automated_prefixes)
        for t in ['<task-notification>x', '<USER_REQUEST>x', '<cross-session-message from="a">x',
                  '[relay] 요청', '[relay·no-reply] 알림', '<agent-message from="b">x',
                  '<teammate-message teammate_id="c">x']:
            self.assertFalse(parse.human_text(t), t)
            self.assertFalse(parse.human_text(' \n' + t), t)
        self.assertTrue(parse.human_text('커밋해 줘'))

    def test_cli_automated_prefix_and_topic_keywords(self):
        with tempfile.TemporaryDirectory() as d:
            home = Path(d)
            path = home / '.claude/projects/a/a.jsonl'
            path.parent.mkdir(parents=True)
            rows = [{'timestamp': '2026-03-14T01:00:00Z', 'sessionId': 's', 'cwd': '/p/demo', 'type': 'user',
                     'uuid': str(i), 'message': {'content': text}}
                    for i, text in enumerate(['[bot] 코드 테스트', '[ping] 코드 테스트', '오늘 플럼브 얘기'])]
            path.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n', encoding='utf-8')
            keywords = home / 'topics.txt'
            keywords.write_text('# comment\nculture_content 플럼브\n', encoding='utf-8')
            out = home / 'result.json'
            result = subprocess.run([sys.executable, str(Path(parse.__file__)), '--home', str(home),
                '--device', 'test', '--automated-prefix', '[bot]', '--automated-prefix', '[ping]',
                '--topic-keywords', str(keywords), '--out', str(out)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(out.read_text())['test']
            self.assertEqual(data['totals']['prompts'], 1)
            self.assertEqual(data['topics']['prompt_count'], 1)
            bad = home / 'bad.txt'
            bad.write_text('nosuchtopic 단어\n', encoding='utf-8')
            result = subprocess.run([sys.executable, str(Path(parse.__file__)), '--home', str(home),
                '--device', 'test', '--topic-keywords', str(bad), '--out', str(out)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 2)
            self.assertIn('unknown topic', result.stderr)

    def test_topic_keywords_file_adds_literal_words(self):
        saved = dict(parse.TOPIC_PATTERNS)
        self.addCleanup(lambda: (parse.TOPIC_PATTERNS.clear(), parse.TOPIC_PATTERNS.update(saved)))
        self.assertEqual(parse.topic_scores('플럼브 a.b')['culture_content'], 0)
        parse.add_topic_keywords({'culture_content': ['플럼브', 'a.b']})
        self.assertEqual(parse.topic_scores('플럼브 a.b')['culture_content'], 4)
        self.assertEqual(parse.topic_scores('axb')['culture_content'], 0)


if __name__ == '__main__':
    unittest.main()
