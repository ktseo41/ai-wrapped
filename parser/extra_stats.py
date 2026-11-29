"""Offline aggregates. Prompt excerpts are bounded sensitive_* / intent labels."""
import bisect
import collections as C
import copy
import datetime as D
import re
import unicodedata
import hashlib
from output_privacy import excluded_names_absent

# Ordered, conservative whole-prompt grammars. Actions outrank acknowledgment;
# status questions outrank execution. No arbitrary substring classification.
INTENT_RULES = {
    '진행상황?': r'진행\s*상황(?:은|이|어때|어때요|알려줘)?|진행\s*중(?:이야|인가|인가요)?|어디까지(?:\s*(?:됐어|했어|했니|왔어))?|됐어|끝났어|완료됐어|상황은|지금은',
    '커밋': r'커밋(?:\s*(?:해|해줘|해\s*줘|하자|하고|해요|해줘요|해주세요))?|푸시(?:\s*(?:해|해줘|하고))?|배포(?:\s*(?:해|해줘|하고))?',
    '한글로': r'(?:한글|한국어)로(?:\s*(?:답|답해|답해줘|답변|답변해|답변해줘|설명|설명해|말해|해줘))?',
    '진행해': r'(?:진행|계속|재개|시작)(?:\s*(?:해|해줘|해\s*줘|하자|해봐|해\s*봐|하고|해요|해줘요|해주세요|해보자|해보자고))?|다음(?:\s*(?:으로|단계|단계로))?|고고|ㄱㄱ|go|해봐',
    '재시도': r'재시도(?:해|해줘)?|다시\s*(?:해|해봐|해줘|시도해|시도해줘)',
    '설치': r'설치(?:해|해줘|해\s*줘|하자)?',
    '로그인 완료': r'로그인(?:했어|했어요|완료|했음)',
    '확인': r'확인(?:해|해줘|해\s*줘|해봐|해\s*봐)?',
    '설명': r'설명(?:해|해줘|해\s*줘)?|알려줘',
    '중지': r'중지(?:해|해줘)?|멈춰|그만(?:해)?|취소(?:해|해줘)?',
    '저장': r'저장(?:해|해줘|해\s*줘)?',
    '요약': r'요약(?:해|해줘|해\s*줘)?|정리(?:해|해줘|해\s*줘)?',
    '고마워': r'고마워|고맙다|감사(?:해|합니다)?|thanks|thank\s*you',
    '좋아': r'좋아|좋아요|좋습니다|응+|네+|넵|오케이|ㅇㅋ|그래|그래요|그렇게\s*하자|ㅇㅇ|굿|ok(?:ay)?|yes',
}
INTENT_FILLER = r'좋아|좋아요|좋습니다|응+|네+|넵|오케이|ㅇㅋ|그래|그래요|그렇게\s*하자|ㅇㅇ|굿|ok(?:ay)?|일단|좀|그럼|오|웅|예|옙'


def intent_group(text):
    original = re.sub(r'\s+', ' ', text).strip()
    if not 1 <= len(text) <= 20 or UNSAFE_PHRASE.search(original):
        return None
    value = normalize_phrase(original)
    # Preserve negations, conditionals and quoted words as unclassified.
    for name, rule in INTENT_RULES.items():
        if re.fullmatch(r'(?:(?:' + rule + '|' + INTENT_FILLER + r')[\s,!.?~]*)+', value, re.I):
            if re.search(r'커밋' if name == '커밋' else rule, value, re.I):
                return name
    return None


def ranked_intents(groups, labels):
    rows, unavailable = [], 0
    for name, variants in sorted(groups.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))[:15]:
        representative = min(variants, key=lambda k: (-variants[k], k))
        if representative not in labels:
            unavailable += 1
            continue
        rows.append({'name': name, 'count': sum(variants.values()),
                     'variant_count': len(variants), 'phrase': labels[representative]})
    return rows, unavailable

DIMS = ('by_tool', 'by_model', 'hourly', 'weekday', 'monthly', 'daily')
# Match before truncating so a prefix never exposes half an address or path.
URL = r'(?<![\w.-])(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>"\']+|(?<![\w.-])(?:[\w-]+\.)+[A-Za-z]{2,63}(?:/[^\s]*)?'
EMAIL = r'(?<![\w.+-])[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}'
PATH = r'(?:[A-Za-z]:[\\/]|~[\\/]|(?<!\w)[\\/]|(?:\.{1,2})[\\/])[^\s<>"\']+|\b[\w.-]+[\\/][\w./\\-]+'
PRIVATE = re.compile('|'.join((EMAIL, URL, PATH, r'\d+')), re.I)
UNSAFE_PHRASE = re.compile('|'.join((EMAIL, URL, PATH, r'\d{6,}',
    r'[`{}\[\];=<>$|\\]|\b(?:def|class|import|const|let|var|return|function|SELECT|INSERT|sudo|npm|python3?)\b|(?:\w+\([^)]*\))|\*\*\* (?:Begin|Update)|(?:\w+\.(?:py|js|ts|json|sh|md|txt))\b|^(?:git|ls|pwd|cd|cat|rg|curl|wget|rm|pip|pnpm|yarn|echo|printf|bash|node)(?:\s+[A-Za-z./-]|$)|^[a-z_][a-z0-9_-]*:\s|\b[a-z_]\w*\s*[+*%]\s*(?:[a-z_]\w*|\d+)\b')), re.I)
ACK = r'(?:오케이|알겠습니다|알겠어요|알겠어|알았어|좋습니다|좋아요|좋아|그래요|그래|넵|네+|응+|ㅇ{2,}|오+|예|웅|옙|굿|ㅋ+|ㅎ+|ok(?:ay)?|yes|sure)'
ACK_PREFIX = re.compile(r'^' + ACK + r'(?:[\s,!.?~]+|$)', re.I)
ENDING = re.compile(r'(?:해\s*줘|해\s*봐|하자|해|고|요)$')
NON_COMMANDS = {'/tmp', '/home', '/users', '/var', '/etc', '/private', '/root',
                '/usr', '/bin', '/opt', '/dev', '/volumes', '/windows'}


def strip_acknowledgments(value):
    while True:
        shortened = ACK_PREFIX.sub('', value, count=1).strip()
        if shortened == value:
            return value
        value = shortened


def phrase_group_key(value):
    """Lexical grouping only: keep word boundaries and at least two core letters."""
    core = strip_acknowledgments(value)
    if not core:
        return value
    while True:
        shorter = ENDING.sub('', core, count=1).strip()
        if shorter == core or len(shorter) < 2 or not re.fullmatch(r'[가-힣\s]+', shorter):
            return core
        core = shorter


def slash_command(text):
    value = text.strip().split(maxsplit=1)
    command = value[0].lower() if value else ''
    if (re.fullmatch(r'/[a-z][a-z0-9:_-]{0,38}', command)
            and command not in NON_COMMANDS and not re.search(r'\d{6,}', command)):
        return command
    return None


def spoken_excerpt(text):
    value = normalize_phrase(text)
    if text.lstrip().startswith('/') or (len(value) <= 8 and not strip_acknowledgments(value)):
        return None
    snippet = excerpt(text)
    # Redaction markers, spaces and punctuation are not remaining letters.
    visible = snippet.replace('[가림]', '')
    return snippet if sum(c.isalnum() for c in visible) >= 5 else None


def excerpt(text):
    text = text.replace('\r', ' ').replace('\n', ' ')
    parts, cursor = [], 0
    while cursor < min(30, len(text)) and sum(map(len, parts)) < 30:
        match = PRIVATE.match(text, cursor)
        if match:
            if sum(map(len, parts)) + len('[가림]') > 30:
                break
            parts.append('[가림]')
            cursor = match.end()
        else:
            parts.append(text[cursor])
            cursor += 1
    return ''.join(parts)


def normalize_phrase(text):
    value = re.sub(r'\s+', ' ', text).strip().lower()
    while value and (unicodedata.category(value[-1]).startswith('P') or value[-1] in '~'):
        value = value[:-1].rstrip()
    return value


def phrase_candidate(text):
    value = normalize_phrase(text)
    if not 2 <= len(value) <= 40:
        return None
    if value.startswith('/'):
        # Commands are identifiers, never free-form arguments or file paths.
        return ('slash', value) if (re.fullmatch(r'/[a-z][a-z0-9:_-]{0,38}', value)
            and text.strip().count('/') == 1 and not re.search(r'\d{6,}', value)
            and value not in NON_COMMANDS) else None
    if UNSAFE_PHRASE.search(text):
        return None
    return 'phrase', value


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()


def ratio(n, total):
    return round(n / total, 6) if total else 0.0


def ranked(counts, limit, field):
    return [{field: k, 'count': v} for k, v in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])) if v >= 3][:limit]


def ranked_phrase_groups(groups, labels):
    rows, unavailable = [], 0
    ranked_groups = sorted(groups.items(), key=lambda kv: (-sum(kv[1].values()), kv[0]))
    for _, variants in [(k, v) for k, v in ranked_groups if sum(v.values()) >= 3][:20]:
        representative = min(variants, key=lambda k: (-variants[k], k))
        if representative not in labels:
            unavailable += 1
            continue
        rows.append({'phrase': labels[representative], 'count': sum(variants.values()),
                     'variant_count': len(variants)})
    return rows, unavailable


def empty_anger():
    return {'prompt_count': 0, 'anger_count': 0,
            **{d: {} for d in DIMS}, 'previous_ai_tools': {},
            'previous_ai_observed_count': 0, 'previous_ai_with_tools_count': 0}


def finish_anger(out):
    out['anger_ratio'] = ratio(out['anger_count'], out['prompt_count'])
    for dim in DIMS:
        for z in out[dim].values():
            z['anger_ratio'] = ratio(z['anger_count'], z['prompt_count'])
    for dim, key in [('daily', 'day'), ('hourly', 'hour'), ('weekday', 'weekday')]:
        rows = sorted(out[dim].items(), key=lambda kv: (-kv[1]['anger_count'], int(kv[0]) if dim != 'daily' else kv[0]))
        out['most_angry_' + key] = ({key: rows[0][0], **rows[0][1]} if rows and rows[0][1]['anger_count'] else None)
    out['previous_ai_tools_top_5'] = [{'name': k, 'prompt_count': v}
        for k, v in sorted(out['previous_ai_tools'].items(), key=lambda kv: (-kv[1], kv[0]))[:5]]
    out['most_scolded_min_prompts'] = 30
    candidates = [(model, z) for model, z in out['by_model'].items()
                  if z['prompt_count'] >= 30 and not model.startswith('unknown')]
    candidates.sort(key=lambda item: (-item[1]['anger_count'] / item[1]['prompt_count'], item[0]))
    out['most_scolded_top_5'] = [{'model': model, **z} for model, z in candidates[:5]]
    out['basis'] = 'human prompts; frustration OR profanity; ratio denominator is prompts in each bucket; weekday Monday=0; maxima by count, ties earliest'
    out['model_basis'] = 'first subsequent assistant response in same main conversation before next human prompt; unknown when unobserved; never session primary model'
    out['previous_ai_tools_basis'] = 'distinct tool names in assistant turn since previous human prompt, before anger prompt; Claude/Codex main lane only; each name once per angry prompt'
    return out


def monthly_lengths(histograms):
    out = {}
    for month, hist in sorted(histograms.items()):
        hist = {int(k): v for k, v in hist.items()}
        n = sum(hist.values())
        points, cumulative = [], 0
        for length, count in sorted(hist.items()):
            for target in ((n - 1) // 2, n // 2):
                if cumulative <= target < cumulative + count:
                    points.append(length)
            cumulative += count
        out[month] = {'prompt_count': n, 'mean_chars': round(sum(k*v for k,v in hist.items()) / n, 3) if n else 0,
                      'median_chars': sum(points)/2 if points else 0}
    return out


class ExtraStats:
    def __init__(self, exclusions=()):
        self.prompts = []
        self.responses = C.defaultdict(dict)
        self.phrases, self.slashes = C.Counter(), C.Counter()
        self.phrase_groups = C.defaultdict(C.Counter)
        self.group_labels = {}
        self.exclusions = set(exclusions)
        self.intent_counts = C.defaultdict(C.Counter)
        self.intent_labels = {}
        self.first = self.last = None
        self.first_slash = None
        self.agents = {}
        self.sequence = 0

    def position(self):
        self.sequence += 1
        return self.sequence

    def prompt(self, s, t, text, signals, order=None):
        pos = (t.timestamp(), self.position() if order is None else order)
        row = {'sid': s['id'], 'tool': s['tool'], 'project': s['project'], 'time': t,
               'pos': pos, 'chars': len(text), 'angry': signals['frustration'] or signals['profanity']}
        self.prompts.append(row)
        # Numeric prompt metrics survive; private text never enters label/hash
        # candidates, even if mentioned from an otherwise retained project.
        if not excluded_names_absent(text, self.exclusions):
            return
        intent = intent_group(text)
        if intent:
            original = re.sub(r'\s+', ' ', text).strip()
            variant = fingerprint(original)
            self.intent_counts[intent][variant] += 1
            self.intent_labels[variant] = original
        candidate = phrase_candidate(text)
        if candidate:
            kind, value = candidate
            (self.phrases if kind == 'phrase' else self.slashes)[value] += 1
            if kind == 'phrase':
                original = re.sub(r'\s+', ' ', text).strip()
                # Preserve the actual spelling of representatives, bounded like
                # the existing phrase labels; longer raw forms stay exact-only.
                if len(original) <= 40:
                    variant = fingerprint(original)
                    self.phrase_groups[fingerprint(phrase_group_key(value))][variant] += 1
                    self.group_labels[variant] = original
        command = slash_command(text)
        if command and (self.first_slash is None or pos < self.first_slash[0]):
            self.first_slash = (pos, t.isoformat(), command)
        snippet = spoken_excerpt(text)
        if snippet is None:
            return
        meta = {'timestamp': t.isoformat(), 'date': t.date().isoformat(), 'time': t.strftime('%H:%M:%S'),
                'tool': s['tool'], 'project': s['project'], 'session_id': s['id']}
        endpoint = (pos, meta, snippet)
        if self.first is None or pos < self.first[0]:
            self.first = endpoint
        if self.last is None or pos > self.last[0]:
            self.last = endpoint

    def assistant(self, s, t, model, tools=(), key=None):
        if t is None:
            return
        pos = (t.timestamp(), self.position())
        rows = self.responses[s['id']]
        key = key if key is not None else pos
        if key not in rows:
            rows[key] = {'pos': pos, 'model': model or 'unknown(' + s['tool'] + ')', 'tools': set(tools)}
        else:
            rows[key]['tools'].update(tools)
            rows[key]['pos'] = min(pos, rows[key]['pos'])

    def agent(self, s, t, role):
        if t is None:
            return
        key = 'claude:' + role
        z = self.agents.setdefault(key, {'tool': 'claude', 'agent_type': role, 'call_count': 0,
                    'first_date': t.date().isoformat(), 'last_date': t.date().isoformat(), 'by_project': {}})
        z['call_count'] += 1
        day = t.date().isoformat()
        z['first_date'], z['last_date'] = min(day, z['first_date']), max(day, z['last_date'])
        z['by_project'][s['project']] = z['by_project'].get(s['project'], 0) + 1

    def output(self, sessions):
        anger, lengths = empty_anger(), {}
        prompts = C.defaultdict(list)
        for p in self.prompts:
            prompts[p['sid']].append(p)
        for sid, ps in prompts.items():
            ps.sort(key=lambda p: p['pos'])
            rs = sorted(self.responses[sid].values(), key=lambda r: r['pos'])
            positions = [r['pos'] for r in rs]
            for ix, p in enumerate(ps):
                i = bisect.bisect_right(positions, p['pos'])
                next_pos = ps[ix+1]['pos'] if ix+1 < len(ps) else (float('inf'), 0)
                following = rs[i] if i < len(rs) and rs[i]['pos'] < next_pos else None
                model = following['model'] if following else 'unknown(' + p['tool'] + ')'
                t, angry = p['time'], int(p['angry'])
                for dim, key in [('by_tool', p['tool']), ('by_model', model), ('hourly', str(t.hour)),
                                 ('weekday', str(t.weekday())), ('monthly', t.strftime('%Y-%m')), ('daily', t.date().isoformat())]:
                    z = anger[dim].setdefault(key, {'prompt_count': 0, 'anger_count': 0})
                    z['prompt_count'] += 1
                    z['anger_count'] += angry
                anger['prompt_count'] += 1
                anger['anger_count'] += angry
                hist = lengths.setdefault(t.strftime('%Y-%m'), C.Counter())
                hist[str(p['chars'])] += 1
                if angry and p['tool'] in ('claude', 'codex'):
                    start = bisect.bisect_right(positions, ps[ix-1]['pos']) if ix else 0
                    previous = rs[start:i]
                    if previous:
                        anger['previous_ai_observed_count'] += 1
                    toolnames = {name for r in previous for name in r['tools']}
                    anger['previous_ai_with_tools_count'] += bool(toolnames)
                    for name in toolnames:
                        anger['previous_ai_tools'][name] = anger['previous_ai_tools'].get(name, 0) + 1
        for dim, keys in [('hourly', range(24)), ('weekday', range(7)), ('monthly', (f'2026-{m:02}' for m in range(1,12)))]:
            for k in keys:
                anger[dim].setdefault(str(k), {'prompt_count': 0, 'anger_count': 0})
        for m in range(1,12):
            lengths.setdefault(f'2026-{m:02}', {})
        endpoints = {}
        sensitive = {}
        for key, endpoint in [('first', self.first), ('last', self.last)]:
            endpoints[key] = None
            if endpoint:
                _, meta, text = endpoint
                meta = dict(meta)
                meta['project'] = sessions.get(meta['session_id'], {}).get('project', meta['project'])
                endpoints[key] = meta
                sensitive[key] = text
        groups, unavailable = ranked_phrase_groups(self.phrase_groups, self.group_labels)
        intents, missing_intents = ranked_intents(self.intent_counts, self.intent_labels)
        return {'schema_version': 1, 'prompt_selection_version': 2,
                'anger': finish_anger(anger), 'monthly_prompt_lengths': monthly_lengths(lengths),
                'prompt_length_histograms': lengths, 'first_last_prompts': endpoints,
                'sensitive_first_last': sensitive,
                'first_slash_command': self.first_slash[2] if self.first_slash else None,
                'first_slash_command_timestamp': self.first_slash[1] if self.first_slash else None,
                'sensitive_top_phrases': ranked(self.phrases, 30, 'phrase'),
                'sensitive_top_phrase_groups': groups,
                'intent_groups': intents,
                'intent_counts_by_hash': {k: dict(v) for k, v in self.intent_counts.items()},
                'intent_unavailable_label_count': missing_intents,
                'phrase_group_counts_by_hash': {k: dict(v) for k, v in self.phrase_groups.items()},
                'phrase_group_unavailable_label_count': unavailable,
                'top_slash_commands': ranked(self.slashes, 10, 'command'),
                'phrase_counts_by_hash': {fingerprint(k): v for k,v in self.phrases.items()},
                'slash_counts_by_hash': {fingerprint(k): v for k,v in self.slashes.items()},
                'claude_agent_types': self.agents}


def project_session_cards(sessions, projects):
    longest_projects, one_day = [], C.Counter({f'2026-{m:02}': 0 for m in range(1, 12)})
    for name, z in projects.items():
        days = z.get('activity_dates', [])
        if not days:
            continue
        row = {'name': name, 'first_date': days[0], 'last_date': days[-1], 'usage_days': len(days),
               'span_days': (D.date.fromisoformat(days[-1]) - D.date.fromisoformat(days[0])).days,
               'activity_dates_estimated': z.get('activity_dates_estimated', False)}
        longest_projects.append(row)
        if len(days) == 1:
            one_day[days[0][:7]] += 1
    longest_sessions = []
    for s in sorted(sessions, key=lambda s: (-s['active_seconds'], s.get('start') or '', s['id']))[:3]:
        longest_sessions.append({**{k: s.get(k) for k in ('id','active_seconds','message_count','tool','device','project','start','end')},
                                 'date': s['start'][:10] if s.get('start') else None})
    return {'longest_projects_5': sorted(longest_projects, key=lambda z: (-z['span_days'], -z['usage_days'], z['name']))[:5],
            'one_day_projects_by_month': dict(sorted(one_day.items())),
            'longest_sessions_3': longest_sessions}


def agent_roster(claude_types, sessions, devices):
    roster = copy.deepcopy(claude_types)
    execs = dict.fromkeys(devices, 0)
    for s in sessions:
        kind = s.get('kind')
        if s['tool'] != 'codex' or kind not in ('subagent', 'exec') or not s.get('start'):
            continue
        key = 'codex:' + kind
        z = roster.setdefault(key, {'tool': 'codex', 'agent_type': kind, 'call_count': 0,
                'first_date': s['start'][:10], 'last_date': s['end'][:10], 'by_project': {}})
        z['call_count'] += 1
        z['first_date'] = min(z['first_date'], s['start'][:10])
        z['last_date'] = max(z['last_date'], s['end'][:10])
        z['by_project'][s['project']] = z['by_project'].get(s['project'], 0) + 1
        if kind == 'exec':
            execs[s['device']] += 1
    for z in roster.values():
        z['representative_project'] = min(z['by_project'], key=lambda k: (-z['by_project'][k], k))
        z['basis'] = 'explicit Task/Agent tool calls' if z['tool'] == 'claude' else 'distinct delegated rollout sessions; creation call count not reconstructable'
    return {'types': roster, 'codex_exec_sessions_by_device': execs}


def merge_extra(devices, sessions, projects):
    available = {d: data['extra'] for d, data in devices.items() if 'extra' in data}
    coverage = {'coverage_devices': list(available), 'missing_devices': [d for d in devices if d not in available],
                'coverage_label': ' + '.join(available) + (' 만' if len(available) == 1 else ''),
                'cross_device_prompt_dedup_available': False}
    out = {'schema_version': 1, **coverage}
    anger, lengths, claude = empty_anger(), {}, {}
    for data in available.values():
        if data.get('schema_version') != 1:
            raise ValueError('unsupported extra schema')
        a = data['anger']
        for k in ('prompt_count', 'anger_count', 'previous_ai_observed_count', 'previous_ai_with_tools_count'):
            anger[k] += a[k]
        for dim in DIMS:
            for key, counts in a[dim].items():
                z = anger[dim].setdefault(key, {'prompt_count': 0, 'anger_count': 0})
                for k in z:
                    z[k] += counts[k]
        for k,v in a['previous_ai_tools'].items():
            anger['previous_ai_tools'][k] = anger['previous_ai_tools'].get(k,0) + v
        for month, hist in data['prompt_length_histograms'].items():
            z = lengths.setdefault(month, C.Counter())
            z.update(hist)
        for key, src in data['claude_agent_types'].items():
            if key not in claude:
                claude[key] = copy.deepcopy(src)
            else:
                z = claude[key]
                z['call_count'] += src['call_count']
                z['first_date'], z['last_date'] = min(z['first_date'],src['first_date']), max(z['last_date'],src['last_date'])
                for k,v in src['by_project'].items():
                    z['by_project'][k] = z['by_project'].get(k,0)+v
    out['anger'] = {**finish_anger(anger), **coverage} if available else None
    out['monthly_prompt_lengths'] = monthly_lengths(lengths) if available else None
    endpoint_sources = {d: data for d, data in available.items() if data.get('prompt_selection_version') == 2}
    out['prompt_selection_version'] = 2
    out['prompt_selection_coverage_devices'] = list(endpoint_sources)
    out['prompt_selection_missing_devices'] = [d for d in devices if d not in endpoint_sources]
    endpoints, sensitive = {}, {}
    for key in ('first','last'):
        choices = [(data['first_last_prompts'][key]['timestamp'], d, data)
                   for d,data in endpoint_sources.items() if data['first_last_prompts'].get(key)]
        if choices:
            _, d, data = (min if key == 'first' else max)(choices, key=lambda v: (v[0],v[1]))
            endpoints[key] = {**copy.deepcopy(data['first_last_prompts'][key]), 'device': d}
            sensitive[key] = data['sensitive_first_last'][key]
        else:
            endpoints[key] = None
    out['first_last_prompts'], out['sensitive_first_last'] = endpoints, sensitive
    slash_choices = [(data['first_slash_command_timestamp'], d, data['first_slash_command'])
                     for d, data in endpoint_sources.items() if data.get('first_slash_command')]
    first_slash = min(slash_choices) if slash_choices else None
    out['first_slash_command'] = first_slash[2] if first_slash else None
    out['first_slash_command_timestamp'] = first_slash[0] if first_slash else None
    group_sources = {d: data for d, data in available.items() if 'phrase_group_counts_by_hash' in data}
    groups, labels = C.defaultdict(C.Counter), {}
    for data in group_sources.values():
        for key, variants in data['phrase_group_counts_by_hash'].items():
            groups[key].update(variants)
        labels.update({fingerprint(row['phrase']): row['phrase'] for row in data['sensitive_top_phrase_groups']})
    out['sensitive_top_phrase_groups'], out['phrase_group_unavailable_label_count'] = ranked_phrase_groups(groups, labels)
    out['phrase_group_coverage_devices'] = list(group_sources)
    out['phrase_group_missing_devices'] = [d for d in devices if d not in group_sources]
    out['phrase_group_merge_note'] = 'exact core/variant hash counts; representative is most frequent original spelling; ties by variant hash; labels limited to device top 20 representatives; unavailable global representatives omitted and counted'
    intent_sources = {d: data for d, data in available.items() if 'intent_counts_by_hash' in data}
    intents, intent_labels = C.defaultdict(C.Counter), {}
    for data in intent_sources.values():
        for name, variants in data['intent_counts_by_hash'].items():
            intents[name].update(variants)
        intent_labels.update({fingerprint(row['phrase']): row['phrase'] for row in data['intent_groups']})
    out['intent_groups'], out['intent_unavailable_label_count'] = ranked_intents(intents, intent_labels)
    out['intent_coverage_devices'] = list(intent_sources)
    out['intent_missing_devices'] = [d for d in devices if d not in intent_sources]
    out['intent_merge_note'] = 'sum observations; distinct original variant hashes; most frequent original representative; unexposed winners omitted and counted; no cross-device prompt dedup'
    for kind, field, limit in [('phrase','sensitive_top_phrases',30), ('slash','top_slash_commands',10)]:
        if len(available) == 1:
            out[field] = copy.deepcopy(next(iter(available.values()))[field])
            out[kind + '_unavailable_label_count'] = 0
            continue
        counts, labels = C.Counter(), {}
        labelkey = 'phrase' if kind == 'phrase' else 'command'
        for data in available.values():
            counts.update(data[kind + '_counts_by_hash'])
            labels.update({fingerprint(row[labelkey]): row[labelkey] for row in data[field]})
        candidates = sorted(((k,v) for k,v in counts.items() if v>=3), key=lambda kv: (-kv[1], labels.get(kv[0],kv[0])))[:limit]
        out[field] = [{labelkey: labels[k], 'count': v} for k,v in candidates if k in labels]
        out[kind + '_unavailable_label_count'] = sum(k not in labels for k,v in candidates)
    out['phrase_merge_note'] = 'exact hash counts; raw labels limited to device top 30/10; unexposed global winners counted separately; no prompt candidates serialized outside sensitive keys'
    out.update(project_session_cards(sessions, projects))
    out['subagent_roster'] = {**agent_roster(claude, sessions, devices), 'claude_type_coverage': coverage,
                            'codex_coverage_devices': list(devices), 'codex_session_dedup_applied': True,
                            'claude_call_cross_device_dedup_available': False}
    out['subagent_roster']['codex_exec_observed_sessions_by_device'] = {
        d: sum(s['tool'] == 'codex' and s.get('kind') == 'exec' for s in data['sessions'])
        for d, data in devices.items()}
    return out


# Common AI chat services whose addresses carry a conversation ID.
# Column names of the conversation table map to these domains.
WEB_CHAT_SERVICES = {
    'chatgpt': 'chatgpt.com', 'claude': 'claude.ai', 'gemini': 'gemini.google.com',
    'grok': 'grok.com', 'perplexity': 'perplexity.ai', 'copilot': 'copilot.microsoft.com',
    'deepseek': 'chat.deepseek.com', 'mistral': 'chat.mistral.ai', 'le chat': 'chat.mistral.ai',
    'meta ai': 'meta.ai', 'poe': 'poe.com',
}


def web_service_domain(name):
    key = re.sub(r'[\W\d_]+$', '', unicodedata.normalize('NFKC', name)).strip().lower()
    return WEB_CHAT_SERVICES.get(key)


def parse_web_activity(path, as_of=None):
    """Read only the two explicitly requested Markdown tables; omit account text.

    Visits table: `| 도메인 | 1월 | ... | N월 | 합계 |`.
    Conversations table: `| 월 | ChatGPT | Claude | ... |` with the same months.
    """
    text = path.read_text(encoding='utf-8')
    visits, conversations = {}, {}
    months, services = None, None
    mode = None
    for line in text.splitlines():
        if not line.strip().startswith('|'):
            if line.startswith('#'):
                mode = None
            continue
        cells = [c.strip().replace('**','') for c in line.strip().strip('|').split('|')]
        if cells[0] == '도메인':
            if cells[-1] != '합계' or not all(re.fullmatch(r'\d+월', c) for c in cells[1:-1]):
                raise ValueError('invalid web visits header')
            months = [int(c[:-1]) for c in cells[1:-1]]
            if months != list(range(1, len(months) + 1)) or not 1 <= len(months) <= 12:
                raise ValueError('invalid web month')
            mode = 'visits'
            continue
        if cells[0] == '월' and len(cells) >= 2:
            # Any other month table (e.g. app activity) is skipped.
            domains = [web_service_domain(c) for c in cells[1:]]
            mode = None
            if all(domains):
                if conversations or len(set(domains)) != len(domains):
                    raise ValueError('duplicate web conversations table or column')
                services, mode = domains, 'conversations'
            continue
        if all(re.fullmatch(r'[-: ]+', c) for c in cells):
            continue
        if mode == 'visits':
            if len(cells) != len(months) + 2 or not re.fullmatch(r'[a-z0-9./-]+', cells[0]):
                raise ValueError('invalid web visits row')
            values = [int(c.replace(',','')) for c in cells[1:]]
            if sum(values[:-1]) != values[-1]:
                raise ValueError('web visits total mismatch')
            visits[cells[0]] = {'monthly': {f'2026-{m:02}': n for m, n in zip(months, values)}, 'total': values[-1]}
        elif mode == 'conversations' and re.fullmatch(r'\d+월', cells[0]):
            if len(cells) != len(services) + 1:
                raise ValueError('invalid web conversations row')
            month = int(cells[0][:-1])
            if month not in (months or ()):
                raise ValueError('invalid web month')
            conversations[f'2026-{month:02}'] = dict(zip(services, (int(c.replace(',','')) for c in cells[1:])))
    if not visits or not months or len(conversations) != len(months):
        raise ValueError('missing requested web tables')
    last = D.date(2026, 12, 31) if months[-1] == 12 else D.date(2026, months[-1] + 1, 1) - D.timedelta(days=1)
    if as_of:
        last = min(last, D.date.fromisoformat(as_of))
    return {'source': 'Google 내 활동 Chrome 기록', 'source_file': path.name,
            'period': {'start': '2026-01-01', 'end': last.isoformat(), 'timezone': 'Asia/Seoul'},
            'domain_visits': visits, 'total_visits': sum(z['total'] for z in visits.values()),
            'monthly_visits': {m: sum(z['monthly'][m] for z in visits.values()) for m in conversations},
            'monthly_conversations': conversations,
            'conversation_totals': {k: sum(z[k] for z in conversations.values()) for k in services},
            'notes': 'last month may be partial; Chrome saved visits, not prompt counts; conversation IDs deduplicated within each month; zero means none in the remaining history, not unused; Gemini app activity excluded'}


def extra_checks(extra):
    from delegated_correction import uncorrected_view
    a = uncorrected_view(extra['anger'])
    if a is None:
        return {}
    return {'extra_anger_dimensions_conserved': all(sum(z['prompt_count'] for z in a[d].values()) == a['prompt_count']
                and sum(z['anger_count'] for z in a[d].values()) == a['anger_count']
                and all(0 <= z['anger_count'] <= z['prompt_count'] for z in a[d].values()) for d in DIMS),
            'extra_monthly_prompt_counts_conserved': sum(z['prompt_count'] for z in extra['monthly_prompt_lengths'].values()) == a['prompt_count'],
            'extra_snippets_bounded': all(len(s)<=30 for s in extra['sensitive_first_last'].values()),
            'extra_phrases_bounded': len(extra['sensitive_top_phrases']) <= 30 and all(2<=len(z['phrase'])<=40 and z['count']>=3 for z in extra['sensitive_top_phrases']),
            'extra_phrase_groups_bounded': len(extra.get('sensitive_top_phrase_groups', [])) <= 20 and all(
                2 <= len(z['phrase']) <= 40 and z['count'] >= 3 and 1 <= z['variant_count'] <= z['count']
                for z in extra.get('sensitive_top_phrase_groups', [])),
            'extra_intent_groups_bounded': len(extra.get('intent_groups', [])) <= 15 and all(
                1 <= len(z['phrase']) <= 20 and z['count'] > 0 and 1 <= z['variant_count'] <= z['count']
                and intent_group(z['phrase']) == z['name'] for z in extra.get('intent_groups', [])),
            'extra_spoken_snippets_have_visible_text': all(
                spoken_excerpt(s) is not None for s in extra['sensitive_first_last'].values()),
            'extra_first_slash_is_name_only': extra.get('first_slash_command') is None or (
                slash_command(extra['first_slash_command']) == extra['first_slash_command'])}
