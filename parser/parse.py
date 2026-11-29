#!/usr/bin/env python3
"""Local-only, streaming 2026 AI usage aggregation. Python standard library only.

Prompt text is serialized only in bounded sensitive_* fields and intent labels.
Source files are never modified. Temporary data lives beside this script in tmp/.
"""
import argparse
import collections as C
import datetime as D
import hashlib
import json
import os
from pathlib import Path
import random
import re
import shlex
import shutil
import sqlite3
import statistics
import time
from extra_stats import ExtraStats, extra_checks
from output_privacy import excluded_names_absent
from claude_backfill import read_monitors, build_backfill, adoption_records, backfill_checks
from claude_stats_cache import read_stats_cache, build_stats_evidence
from coverage_compare import add_period_analysis, comparison_checks

TZ = D.timezone(D.timedelta(hours=9))  # --utc-offset 로 바꾼다
START = D.datetime(2026, 1, 1, tzinfo=TZ)
END = D.datetime(2026, 12, 31, tzinfo=TZ)  # exclusive; --start/--end 로 바꾼다
FIELDS = ('input_noncache', 'output', 'cache_write', 'cache_read', 'reasoning')
STOP = set('이거 이게 이건 그거 그냥 지금 일단 다시 아니 그리고 그래서 그런데 있는 없는 하는 하면 해서 해줘 주세요 해주세요 해봐 좀 더 수 것 거 나 내 너 우리 어떤 어떻게 이렇게 저렇게 대한 위해 통해 모두 해당 관련 현재 이제 먼저 다음 확인 작업 사용 경우 내용 부분 정도 하나 내가 네가 있는지 없는지 있는데 합니다 입니다 있어요 없어요 좋겠어 할까 할게 하고 싶어 필요 합니다 해볼래 부탁 please thanks thank you this that these those with from have has been will would could should can not the and for are was were you your into about what when where how then than also use using do does did get make let its it to in on at of as is be a an or if by we our me my no yes ok okay'.split())
THANK = re.compile(r'고마워|감사|thanks|thank you|please|부탁', re.I)
FRUSTRATED = re.compile(r'왜 안|안 돼|안돼|다시|아니|틀렸|wrong', re.I)
SAFE_NAME = re.compile(r'^[\w .+()@:-]{1,160}$', re.UNICODE)
MODEL_RE = re.compile(rb'^(?:gemini|claude|gpt|o[1-9]|grok|MODEL_)[a-zA-Z0-9_.:-]{1,100}$')
SAFE_KOREAN_WORDS = set('코드 테스트 빌드 업데이트 수정 디자인 모델 도구 파일 프로젝트 데이터 파이썬 자바스크립트 타입스크립트 커밋 리뷰 배포 서버 클라이언트 이미지 검색 브라우저 스킬 에이전트 프롬프트 화면 버튼 메뉴 설정 실행 결과 오류 버그 문제 기능 추가 삭제 변경 개선 적용 저장 분석 정리 요약 생성 구현 확인 요청 페이지 목록 구조 경로 폴더 문서 번역 설명 방법 이름 날짜 시간 기록 로그 토큰 캐시 입력 출력 세션 비용 가격 집계 전체 각각 실제 기본 옵션 버전 내용 작업 상태 연결 설치 로컬 원격 자동 수동 시작 종료 완료 진행 계획 참고 기준 위치 크기 색상 스타일 레이아웃 컴포넌트 링크 텍스트 한글 한국어 영어 질문 답변 명령 터미널 윈도우 맥 리눅스 가능 필요한 원하는 보여줘 알려줘 만들어줘 바꿔줘 고쳐줘 찾아줘 정리해줘 확인해줘 설명해줘 추가해줘 삭제해줘 수정해줘 적용해줘 저장해줘 실행해줘 분석해줘 구현해줘 처리해줘 해보자 제대로 정확히 간단히 빠르게 자세히 비슷하게 기존 새로운 최신 이전 나중에 이번 해당 함께 여러 다른 작은 많은 모든 같은'.split())

# Explicit, offline dictionaries. Korean stems intentionally match inflections;
# English words use boundaries so e.g. "greatest"/"classical" do not match.
TOPIC_RULES = {
    'code': (r'코드|버그|오류|에러|디버[깅그]|리팩[터토]|테스트|빌드|배포|커밋|브랜치|풀리퀘|구현|개발|컴파일|함수|변수|의존성|패키지|저장소|깃허브|깃랩|머지|프론트엔드|백엔드|데이터베이스',
             r'\b(?:code|coding|bug|fix|debug\w*|refactor\w*|tests?|testing|tested|build|deploy\w*|git|github|commit|branch|merge|pull request|implement\w*|api|sdk|python|javascript|typescript|rust|sql|npm|pnpm|docker|backend|frontend)\b'),
    'ui_design': (r'디자인|레이아웃|화면|색상|폰트|서체|버튼|타이포|컴포넌트|반응형|다크모드|여백|테마|아이콘|랜딩|모바일|접근성|시각화',
                  r'\b(?:ui|ux|design\w*|layout|css|tailwind|font\w*|typography|button|responsive|figma|spacing|dashboard|landing|a11y|accessibility)\b'),
    'motion_media_game': (r'애니메이션|애니메이팅|모션|영상|동영상|비디오|렌더링|게임|스프라이트|트랜지션|이징|셰이더|쉐이더|쓰리디|입체|블렌더',
                          r'\b(?:animat\w*|motion|video|3d|game\w*|unity|unreal|blender|sprite\w*|shader\w*|transition|keyframe\w*|three\.js|webgl)\b'),
    'writing_docs': (r'글쓰기|글을|글 써|작성|번역|문서|대본|블로그|보고서|윤문|요약|맞춤법|문장|이메일|메일|소개서|보도자료|마크다운|피피티|슬라이드',
                     r'\b(?:writ\w*|translat\w*|document\w*|docs?|blog|report|proofread\w*|summari[sz]\w*|readme|markdown|email|slides?|presentation|pdf|docx)\b'),
    'research': (r'리서치|조사|검색|비교|가격|뉴스|찾아|찾아봐|찾아줘|알아봐|알아보|정보|확인해봐|최신|출처|팩트|검증|서치|크롤링',
                 r'\b(?:research|search|look up|find|compar\w*|price\w*|news|latest|sources?|fact.check|brows\w*|crawl\w*)\b'),
    'life_finance': (r'구매|쇼핑|예약|요금제|주식|세금|여행|호텔|항공|숙소|건강|병원|증상|운동|식단|부동산|보험|금융|투자|경제|시황|금리|환율|연금|예금|적금|대출|카드사|맛집|식당|점심|저녁|배송|쿠팡|아마존|아이허브|가성비|재테크',
                     r'\b(?:shop\w*|buy|purchas\w*|travel|hotel|flight|health|medical|fitness|diet|stock\w*|invest\w*|financ\w*|tax\w*|etf|mortgage|insurance|restaurant|amazon|shipping)\b'),
    'culture_content': (r'음악|노래|가수|앨범|플레이리스트|영화|드라마|소설|독서|책 추천|책을|웹툰|만화|유튜브|팟캐스트|콘텐츠|컨텐츠|아이돌|가사|공연|콘서트',
                        r'\b(?:music|song\w*|singer|album|playlist|movie\w*|film|cinema|book\w*|novel\w*|podcast\w*|youtube|netflix|lyrics|concert|content)\b'),
    'learning': (r'공부|학습|과제|강의|시험|개념|원리|설명해|설명해줘|설명해봐|튜토리얼|수학|물리|논문|증명|배우|배워|이해가|알려줘',
                 r'\b(?:study|learn\w*|homework|lecture|exam\w*|concept|explain\w*|tutorial|teach|math\w*|physics|paper|proof)\b'),
    'counseling': (r'고민|상담|걱정|조언|불안|우울|외로|슬퍼|슬프|힘들|스트레스|인간관계|자존감|어떻게 해야|어떡해|속상|마음이|감정',
                   r'\b(?:advice|counsel\w*|worr\w*|anxious|anxiety|depress\w*|lonely|stress\w*|feelings?|relationship)\b'),
    'agent_ops': (r'에이전트|세션|위임|모델|사용량|토큰|프롬프트|스킬|설정|컨텍스트|클로드|코덱스|제미나이|워크트리|구독|컴팩트|컴팩션|하위.?에이전트',
                  r'\b(?:agent\w*|session\w*|delegat\w*|model\w*|usage|token\w*|prompt\w*|skill\w*|config\w*|settings?|context|claude|codex|gemini|grok|goose|mcp|worktree|compact\w*)\b'),
}
TOPIC_LABELS = dict(zip((*TOPIC_RULES, 'other'), (
    '코드 작업', 'UI·디자인', '애니메이션·모션·영상·3D·게임', '글쓰기·번역·문서',
    '리서치·정보 찾기', '생활·쇼핑·여행·건강·금융', '음악·영화·책·콘텐츠',
    '공부·학습', '고민·상담·감정', '에이전트 운영', '기타')))
TOPIC_PATTERNS = {k: tuple(re.compile(p, re.I) for p in ps) for k, ps in TOPIC_RULES.items()}
# Extra prefixes of inputs typed by another program or agent, not a person.
# Set from --automated-prefix (repeatable).
EXTRA_AUTOMATED_PREFIXES = ()


def set_automated_prefixes(prefixes=()):
    global EXTRA_AUTOMATED_PREFIXES
    EXTRA_AUTOMATED_PREFIXES = tuple(p for p in prefixes if p)


def load_topic_keywords(path):
    """UTF-8 lines of `topic word word ...`; # starts a comment. Returns {topic: [words]}."""
    out = {}
    for n, line in enumerate(Path(path).read_text(encoding='utf-8-sig').splitlines(), 1):
        parts = line.split('#', 1)[0].split()
        if not parts:
            continue
        if parts[0] not in TOPIC_RULES:
            raise ValueError(f'line {n}: unknown topic {parts[0]!r}; use one of ' + ', '.join(TOPIC_RULES))
        out.setdefault(parts[0], []).extend(parts[1:])
    return out


def add_topic_keywords(keywords):
    """Add literal, case-insensitive words to topic dictionaries."""
    for topic, words in keywords.items():
        words = sorted({w for w in words if w}, key=len, reverse=True)
        if words:
            TOPIC_PATTERNS[topic] += (re.compile('|'.join(map(re.escape, words)), re.I),)
# Prefer specific subject matter over general activities when scores tie.
TOPIC_PRIORITY = ('counseling', 'life_finance', 'culture_content', 'motion_media_game',
                  'ui_design', 'agent_ops', 'learning', 'writing_docs', 'code', 'research', 'other')
EMOTION_RULES = {
    'frustration': r'왜\s*안|안\s*돼|안\s*되[네냐잖는]|안\s*되겠|틀렸|짜증|답답|제발|다시\s*(?:해|하|고쳐)|(?:^|[\s.!?])아니(?:야|잖아|라고|거든|네|요)?(?:\s|[,!?]|$)|(?:^|\s)또(?:\s|[!?]|$)|!{3,}|([!?])\1{2,}|([아어으악])\2{3,}|\b(?:wrong|frustrat\w*|doesn.t work|not working|try again)\b',
    'profanity': r'[씨시쒸쉬][이ㅣ]*[\s.\d_-]*[발빨벌](?!점)|ㅅ[\s.]*ㅂ|ㅆ[\s.]*ㅂ|존[나니]|좆|ㅈ[\s.]*ㄴ|미친|병신|ㅂ[\s.]*ㅅ|개\s*[-]?\s*(?:같|새끼|새기|소리|지랄|빡|노답)|지랄|빡치|\b(?:w[\W_]*t[\W_]*f|f+[\W_]*u+[\W_]*c+[\W_]*k+(?:ing|ed|er|s)?|f\*+k|shit|bullshit|bitch|asshole|damn)\b',
    'satisfaction': r'좋(?:아|네|다|군|았|습니다)(?![가-힣]*\s*(?:않|없))|완벽|굿|(?:^|\s)오(?:\s|[!~]|$)|맘에\s*들|마음에\s*들|최고|잘\s*했|잘됐|잘\s*됐|\b(?:nice|perfect|great|excellent|awesome|love it|well done)\b',
    'gratitude': r'고마워|고맙|감사|\b(?:thanks|thank\s+you|thankful|grateful)\b',
    'apology': r'미안|죄송|\b(?:sorry|apologi[sz]\w*)\b',
}
EMOTION_PATTERNS = {k: re.compile(p, re.I) for k, p in EMOTION_RULES.items()}


def prose_only(text):
    """Drop fenced code and quoted lines; never return text to output/logging."""
    lines, fence = [], None
    for line in text.splitlines():
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        if marker:
            char = marker[1][0]
            fence = None if fence == char else char if fence is None else fence
            continue
        if fence is None and not line.lstrip().startswith('>'):
            lines.append(line)
    return re.sub(r'`[^`\n]*`', '', '\n'.join(lines))


def topic_scores(text):
    text = prose_only(text)
    # Distinct matched dictionary alternatives, not number of repetitions.
    return {k: 2 * min(5, len({m.group().lower() for p in ps for m in p.finditer(text)}))
            for k, ps in TOPIC_PATTERNS.items()}


def primary_topic(scores):
    return max(TOPIC_PRIORITY, key=lambda k: scores.get(k, 0)) if any(scores.values()) else 'other'


def emotion_signals(text):
    text = prose_only(text)
    # Conservative, local negation guards; these do not parse sarcasm or scope.
    positive = re.sub(r'(?:안\s*좋[가-힣]*|(?:좋|완벽|최고|맘에\s*들|마음에\s*들)[가-힣\s]{0,12}(?:않|없)[가-힣]*)', '', text)
    positive = re.sub(r'\b(?:not|never|isn.t)\s+(?:really\s+)?(?:good|nice|perfect|great|excellent|awesome)\b', '', positive, flags=re.I)
    return {k: bool(p.search(positive if k == 'satisfaction' else text)) for k, p in EMOTION_PATTERNS.items()}


def ratio(n, total):
    return round(n / total, 6) if total else 0.0


def finish_classification(topics, emotions):
    """Recompute derived ratios/ranks after parsing or adding device counts."""
    n, ns = topics['prompt_count'] if topics else 0, topics['session_count'] if topics else 0
    for z in topics['categories'].values() if topics else ():
        z['prompt_ratio'] = ratio(z['prompt_count'], n)
        z['primary_prompt_ratio'] = ratio(z['primary_prompt_count'], n)
        z['session_ratio'] = ratio(z['session_count'], ns)
        z['tool_share'] = {k: ratio(v, z['prompt_count']) for k, v in z['by_tool'].items()}
        z['by_tool_ratio'] = {k: ratio(v, topics['by_tool'].get(k, 0)) for k, v in z['by_tool'].items()}
        for month, m in z['monthly'].items():
            m['prompt_ratio'] = ratio(m['prompt_count'], topics['monthly'].get(month, 0))
            m['primary_prompt_ratio'] = ratio(m['primary_prompt_count'], topics['monthly'].get(month, 0))
        z['top_projects_3'] = [p for p, _ in sorted(z['by_project'].items(), key=lambda x: (-x[1], x[0]))[:3]]
    for e, z in emotions['signals'].items() if emotions else ():
        z['prompt_ratio'] = ratio(z['prompt_count'], emotions['prompt_count'])
        for dimension in ('monthly', 'hourly', 'by_tool'):
            z[dimension + '_ratio'] = {k: ratio(v, emotions[dimension].get(k, 0)) for k, v in z[dimension].items()}
        top = sorted(z['daily'].items(), key=lambda x: (-x[1], x[0]))
        if e in ('frustration', 'satisfaction'):
            emotions['most_' + ('frustrated' if e == 'frustration' else 'satisfied') + '_day'] = (
                {'date': top[0][0], 'prompt_count': top[0][1]} if top else None)
    return topics, emotions


def classification_checks(topics, emotions):
    from delegated_correction import uncorrected_view
    topics, emotions = uncorrected_view(topics), uncorrected_view(emotions)
    n = topics['prompt_count']
    return {
        'topic_primary_prompts_conserved': sum(z['primary_prompt_count'] for z in topics['categories'].values()) == n,
        'topic_primary_sessions_conserved': sum(z['session_count'] for z in topics['categories'].values()) == topics['session_count'],
        'topic_prompt_dimensions_conserved': sum(topics['monthly'].values()) == sum(topics['by_tool'].values()) == n,
        'topic_category_dimensions_conserved': all(
            sum(z['by_tool'].values()) == sum(z['by_project'].values()) == sum(m['prompt_count'] for m in z['monthly'].values()) == z['prompt_count']
            and sum(m['primary_prompt_count'] for m in z['monthly'].values()) == z['primary_prompt_count']
            and 0 <= z['primary_prompt_count'] <= z['prompt_count'] <= n for z in topics['categories'].values()),
        'emotion_prompt_denominator_conserved': emotions['prompt_count'] == sum(emotions['monthly'].values()) == sum(emotions['hourly'].values()) == sum(emotions['by_tool'].values()) == n,
        'emotion_signal_dimensions_conserved': all(
            0 <= z['prompt_count'] <= n and all(sum(z[dim].values()) == z['prompt_count']
                for dim in ('monthly', 'hourly', 'by_tool', 'daily')) for z in emotions['signals'].values()),
    }


def digest(value):
    return hashlib.sha256(str(value).encode('utf-8', 'replace')).hexdigest()[:24]


def blocked(p):
    n = p.name.lower()
    return (n in ('auth.json', '.credentials.json', 'google_accounts.json', '.env')
            or n.startswith(('credentials', 'oauth')) or 'token' in n
            or n.endswith(('.key', '.pem')))


def safe_files(root, pattern):
    if not root.exists():
        return []
    return sorted(p for p in root.rglob(pattern)
                  if p.is_file() and not p.is_symlink() and not blocked(p))


def project(cwd):
    if not isinstance(cwd, str) or not cwd.strip():
        return 'unknown'
    name = cwd.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1]
    # Project names are explicitly allowed, but never retain an email or URL.
    return name[:160] if name and '@' not in name and '\n' not in name else 'unknown'


def project_basename(cwd):
    """Match the actual final folder name, before output sanitization/truncation."""
    return cwd.replace('\\', '/').rstrip('/').rsplit('/', 1)[-1] if isinstance(cwd, str) else None


def exclusion_options(ap):
    ap.add_argument('--exclude-project', action='append', default=[], metavar='NAME',
                    help='exclude an exact project folder name; repeatable, case-sensitive')
    ap.add_argument('--exclusions', type=Path, metavar='FILE',
                    help='UTF-8 project names, one per line; # starts a comment')


def load_exclusions(names=(), path=None):
    excluded = set(names)
    if path is not None:
        for line in Path(path).read_text(encoding='utf-8-sig').splitlines():
            value = line.split('#', 1)[0].strip()
            if value:
                excluded.add(value)
    return excluded


def name(value, fallback='unknown'):
    return value if isinstance(value, str) and SAFE_NAME.fullmatch(value) and '@' not in value else fallback


def stamp(value):
    try:
        if isinstance(value, (int, float)):
            return D.datetime.fromtimestamp(value / (1000 if value > 100_000_000_000 else 1), TZ)
        if isinstance(value, str):
            t = D.datetime.fromisoformat(value.replace('Z', '+00:00'))
            return t.replace(tzinfo=TZ) if t.tzinfo is None else t.astimezone(TZ)
    except (ValueError, OverflowError, OSError):
        pass
    return None


def in_period(t):
    return t is not None and START <= t < END


def zero():
    return dict.fromkeys(FIELDS, 0)


def add(a, b):
    for k in FIELDS:
        a[k] += b.get(k, 0)


def integer(x):
    return max(0, int(x)) if isinstance(x, (int, float)) else 0


def tokens(u, source):
    if source == 'claude':
        return dict(zip(FIELDS, (integer(u.get('input_tokens')), integer(u.get('output_tokens')),
                    integer(u.get('cache_creation_input_tokens')), integer(u.get('cache_read_input_tokens')),
                    integer((u.get('output_tokens_details') or {}).get('thinking_tokens')))))
    if source == 'codex':
        cached = integer(u.get('cached_input_tokens'))
        # Preserve negative accounting corrections from inconsistent cumulative
        # cache counters; clipping here silently invents noncached input tokens.
        return dict(zip(FIELDS, (integer(u.get('input_tokens')) - cached,
                    integer(u.get('output_tokens')), integer(u.get('cache_write_input_tokens')), cached,
                    integer(u.get('reasoning_output_tokens')))))
    if source == 'agy':
        # Verified: cache_read_tokens exceeds input_tokens in most real records.
        return dict(zip(FIELDS, (integer(u.get('input_tokens')), integer(u.get('output_tokens')),
                    0, integer(u.get('cache_read_tokens')), integer(u.get('reasoning_tokens')))))
    if source == 'grok':
        cached = integer(u.get('cachedReadTokens'))
        return dict(zip(FIELDS, (max(0, integer(u.get('inputTokens')) - cached),
                    integer(u.get('outputTokens')), integer(u.get('cacheCreationTokens')), cached,
                    integer(u.get('reasoningTokens')))))
    return zero()


def counter_near_zero_reset(current, previous):
    """Reset only when the entire input+output counter drops near zero.

    The explicit threshold is <=1% of the prior counter, capped at 1,024
    tokens, with a 16-token floor for tiny synthetic/real sessions.
    """
    old = integer(previous.get('input_tokens')) + integer(previous.get('output_tokens'))
    new = integer(current.get('input_tokens')) + integer(current.get('output_tokens'))
    return old > new and new <= max(16, min(1024, old * .01))


def cumulative_delta(current, previous):
    """Positive raw field differences; decreases count zero except near-zero reset."""
    reset = counter_near_zero_reset(current, previous)
    return {k: integer(v) if reset else max(0, integer(v) - integer(previous.get(k)))
            for k, v in current.items() if isinstance(v, (int, float))}


def legacy_cumulative_delta(current, previous):
    return {k: integer(v) - integer(previous.get(k)) if integer(v) >= integer(previous.get(k))
            else integer(v) for k, v in current.items() if isinstance(v, (int, float))}


def text_content(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return '\n'.join(b.get('text', '') for b in content
                         if isinstance(b, dict) and b.get('type') in ('text', 'input_text'))
    return ''


def human_text(text):
    s = text.lstrip()
    return bool(s) and not s.startswith(('<command-name>', '<system-reminder>', '<local-command',
        '[Request interrupted', '# AGENTS.md instructions', '<environment_context>',
        '<INSTRUCTIONS>', '<user_instructions>', '<permissions instructions>',
        '<collaboration_mode>', '<subagent_notification>',
        # 사람이 아니라 다른 에이전트나 프로그램이 넣은 입력
        '<task-notification>', '<USER_REQUEST>', '<cross-session-message', '<agent-message',
        '<teammate-message') + EXTRA_AUTOMATED_PREFIXES)



def claude_input_mode(row, side=False):
    """Execution origin, independent of prompt wording or model identity."""
    if (side or row.get('entrypoint') in ('sdk', 'sdk-cli', 'sdk-ts', 'sdk-py', 'print')
            or row.get('promptSource') in ('sdk', 'agent', 'print')
            or row.get('turnOrigin') in ('sdk', 'agent', 'print')):
        return 'delegated'
    if (row.get('entrypoint') in ('cli', 'claude-desktop', 'claude-vscode')
            or row.get('turnOrigin') == 'human' or row.get('promptSource') in ('typed', 'queued')):
        return 'interactive'
    return None


def first_command(command):
    if not isinstance(command, str):
        return None
    try:
        word = next(iter(shlex.split(command, comments=True)), '')
    except ValueError:
        word = command.strip().split(maxsplit=1)[0] if command.strip() else ''
    # Only a command word, never assignments, paths, URLs, shell fragments.
    if re.fullmatch(r'[A-Za-z0-9_.+-]{1,60}', word) and not word.isdigit():
        return word
    if '/' in word or '\\' in word:
        base = word.replace('\\', '/').rsplit('/', 1)[-1]
        if re.fullmatch(r'[A-Za-z][A-Za-z0-9_.+-]{0,59}', base):
            return base
    return None


class Parser:
    def __init__(self, home, device, exclude_projects=()):
        self.home = Path(home).expanduser()
        self.device = device
        self.started = time.monotonic()
        self.deadline = self.started + 58 * 60
        self.coverage = {}
        self.events = []  # numeric-only finalized usage events
        self.sessions = {}
        self.daily = {}
        self.calls = {}
        self.project_ext = C.defaultdict(C.Counter)
        self.prompt_stats = C.defaultdict(lambda: {'count': 0, 'total_chars': 0, 'max_chars': 0,
            'korean': 0, 'non_korean': 0, 'thanks_monthly': C.Counter(),
            'frustration_monthly': C.Counter(), 'weekday_hour': [[0] * 24 for _ in range(7)]})
        # Hold candidates in memory until session-wide singleton bursts are known.
        # Never spool prompt text to disk; clear it before serializing results.
        self.pending_habits = []
        self.delegated_inputs_excluded = C.Counter({k: 0 for k in ('claude', 'codex', 'agy', 'grok', 'goose')})
        self.delegated_input_reasons = C.defaultdict(C.Counter)
        self.words = C.Counter()
        self.word_prompt_frequency = C.Counter()
        self.claude_prompt_matches = C.defaultdict(list)
        self.claude_delegated_matches = C.defaultdict(list)
        self.histories = {}
        self.human_prompts_daily = C.defaultdict(C.Counter)
        self.diagnostics = C.Counter()
        self.codex_totals = []
        self.codex_comparison = []
        self.counter_anomalies = []
        self.agy_db_cache = {}
        self.finished_sources = []
        # Only numeric feature vectors survive prompt processing; no excerpts.
        self.classification_records = []
        self.classification_sessions = {}
        self.classification_tools = C.defaultdict(C.Counter)
        self.classification_extensions = C.defaultdict(C.Counter)
        self.extra = ExtraStats(exclude_projects)
        self.exclude_projects = set(exclude_projects)
        self.excluded_ids = set()
        self.excluded_sessions = set()
        self.history_aliases = {}
        self.exclusions_prepared = False

    def prepare_exclusions(self):
        """Discover session identities before any aggregation, including late cwd.

        Claude files can split one session across snapshots; history may be the
        only place with a cwd. Codex history IDs refer to rollout UUIDs rather
        than our file-based IDs. No source text or exclusion names are exported.
        """
        if self.exclusions_prepared or not self.exclude_projects:
            return
        cov = C.Counter()  # discovery reads do not inflate source coverage
        codex_alias_groups = C.defaultdict(set)

        def mark(tool, rawid, cwd):
            sid = digest(tool + ':' + str(rawid))
            if project_basename(cwd) in self.exclude_projects:
                self.excluded_ids.add(sid)
            return sid

        for f in safe_files(self.home / '.claude/projects', '*.jsonl'):
            for r in self.rows(f, cov):
                mark('claude', r.get('sessionId') or f.stem, r.get('cwd'))
        for f in safe_files(self.home / '.codex/sessions', 'rollout-*.jsonl'):
            rawid = str(f.relative_to(self.home / '.codex/sessions'))
            file_uuid = re.search(r'([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$', f.stem, re.I)
            sid = digest('codex:' + rawid)
            if file_uuid:
                alias = digest('codex:' + file_uuid[1].lower())
                self.history_aliases[alias] = sid
                codex_alias_groups[alias].add(sid)
            for r in self.rows(f, cov):
                if r.get('type') in ('session_meta', 'turn_context'):
                    p = r.get('payload') or {}
                    mark('codex', rawid, p.get('cwd'))
                    # A metadata ID may name inherited history in a branch.
                    if not file_uuid and r.get('type') == 'session_meta' and p.get('id'):
                        alias = digest('codex:' + str(p['id']))
                        self.history_aliases[alias] = sid
                        codex_alias_groups[alias].add(sid)
        root = self.home / '.gemini/antigravity-cli/brain'
        if root.exists():
            for folder in sorted(root.iterdir()):
                if not folder.is_dir() or folder.is_symlink():
                    continue
                logs = folder / '.system_generated/logs'
                sources = [logs / filename for filename in ('transcript.jsonl', 'transcript_full.jsonl')
                           if (logs / filename).exists()]
                sources = sources or safe_files(logs / 'chunks', '*.jsonl')
                for f in sources:
                    if blocked(f) or f.is_symlink():
                        continue
                    for r in self.rows(f, cov):
                        mark('agy', folder.name, r.get('cwd', r.get('project')))
        for f in safe_files(self.home / '.grok/sessions', 'summary.json'):
            self.check_time()
            try:
                r = json.loads(f.read_bytes())
                info = r.get('info') or {}
                mark('grok', info.get('id', f.parent.name), info.get('cwd'))
            except (OSError, ValueError):
                continue
        for f in safe_files(self.home / '.config/goose/sessions', '*.jsonl'):
            for r in self.rows(f, cov):
                mark('goose', f.stem, r.get('cwd'))
        for tool in ('claude', 'codex'):
            f = self.home / ('.' + tool) / 'history.jsonl'
            if not f.is_file() or f.is_symlink():
                continue
            for r in self.rows(f, cov):
                t = stamp(r.get('timestamp') if tool == 'claude' else r.get('ts'))
                if in_period(t):
                    mark(tool, self.history_rawid(r, t), r.get('project', r.get('cwd')))
        for alias, sids in codex_alias_groups.items():
            if alias in self.excluded_ids or self.excluded_ids.intersection(sids):
                self.excluded_ids.add(alias)
                self.excluded_ids.update(sids)
        self.exclusions_prepared = True

    @staticmethod
    def history_rawid(row, t):
        return str(row.get('sessionId') or row.get('session_id') or
                   'history:' + digest((project_basename(row.get('project', row.get('cwd'))) or 'unknown')
                                       + t.date().isoformat()))

    def excluded(self, sid, t=None, cwd=None):
        sid = self.history_aliases.get(sid, sid)
        if sid in self.excluded_ids or project_basename(cwd) in self.exclude_projects:
            self.excluded_ids.add(sid)
            if in_period(t):
                self.excluded_sessions.add(sid)
            return True
        return False

    def observe_ai(self, s, t, model, tools=(), key=None):
        if not self.session_excluded(s, t) and in_period(t):
            self.extra.assistant(s, t, name(model, 'unknown(' + s['tool'] + ')'),
                                 [name(tool) for tool in tools], key)

    def check_time(self):
        if time.monotonic() > self.deadline:
            raise TimeoutError('58 minute parser budget reached')

    def coverage_for(self, key, relative):
        p = self.home / relative
        self.coverage[key] = {'path': '~/' + relative, 'status': '있음' if p.exists() else '없음',
            'files_read': 0, 'broken_lines': 0, 'records_read': 0, 'deduplicated_lines': 0,
            'first_record': None, 'last_record': None, 'read_errors': 0}
        return self.coverage[key]

    def touch(self, cov, t):
        if in_period(t):
            s = t.isoformat()
            cov['first_record'] = min(cov['first_record'] or s, s)
            cov['last_record'] = max(cov['last_record'] or s, s)

    def rows(self, path, cov):
        self.check_time()
        try:
            # Binary iteration confines UTF-8 decoding errors to one line.
            with path.open('rb') as f:
                cov['files_read'] += 1
                for i, line in enumerate(f):
                    if i % 1000 == 0:
                        self.check_time()
                    if not line.strip():
                        continue
                    try:
                        r = json.loads(line)
                        if not isinstance(r, dict):
                            raise ValueError()
                    except (ValueError, UnicodeDecodeError):
                        cov['broken_lines'] += 1
                        continue
                    cov['records_read'] += 1
                    yield r
        except OSError:
            cov['read_errors'] += 1

    def session(self, tool, raw_id, cwd='unknown', kind='unknown'):
        sid = digest(tool + ':' + str(raw_id))
        if sid not in self.sessions:
            self.sessions[sid] = {'id': sid, 'tool': tool, 'project': project(cwd), 'kind': kind,
                '_project_name': project_basename(cwd),
                'tokens': zero(), 'message_count': 0, 'prompt_count': 0, 'response_count': 0,
                '_times': [], '_days': set(), '_models': set()}
        s = self.sessions[sid]
        if cwd != 'unknown' and s['project'] == 'unknown':
            s['project'] = project(cwd)
            s['_project_name'] = project_basename(cwd)
        if kind != 'unknown':
            s['kind'] = kind
        return s

    def session_excluded(self, s, t=None):
        return self.excluded(s['id'], t, s.get('_project_name', s['project']))

    def day(self, t, tool):
        day = t.date().isoformat()
        return self.daily.setdefault(day, {}).setdefault(tool, {'tokens': zero(), 'prompts': 0,
            '_sessions': set(), 'responses': 0, 'models': {}})

    def message(self, s, t):
        if self.session_excluded(s, t) or not in_period(t):
            return
        s['message_count'] += 1
        s['_times'].append(t.timestamp())
        s['_days'].add(t.date().isoformat())
        self.day(t, s['tool'])['_sessions'].add(s['id'])

    def usage(self, s, t, model, usage, response_count=1):
        if self.session_excluded(s, t) or not in_period(t):
            return
        model = name(model, 'unknown(' + s['tool'] + ')')
        if s['tool'] != 'claude':
            self.observe_ai(s, t, model)
        add(s['tokens'], usage)
        s['response_count'] += response_count
        s['_models'].add(model)
        s['_days'].add(t.date().isoformat())
        s['_times'].append(t.timestamp())
        detail = s.setdefault('usage_by_day_model', {}).setdefault(t.date().isoformat(), {}).setdefault(model, zero())
        add(detail, usage)
        d = self.day(t, s['tool'])
        add(d['tokens'], usage)
        d['responses'] += response_count
        d['_sessions'].add(s['id'])
        md = d['models'].setdefault(model, {'tokens': zero(), 'responses': 0, '_sessions': set()})
        add(md['tokens'], usage)
        md['responses'] += response_count
        md['_sessions'].add(s['id'])
        self.events.append((s['id'], t.date().isoformat(), model, usage, response_count))

    def habit(self, source, t, text, s=None, order=None, input_mode=None):
        if (s is not None and self.session_excluded(s, t)) or not in_period(t) or not human_text(text):
            return
        mode = input_mode or (s or {}).get('_input_mode')
        if mode is None and (s or {}).get('kind') in ('exec', 'subagent', 'interactive'):
            mode = 'interactive' if s['kind'] == 'interactive' else 'delegated'
        self.pending_habits.append((source, t, text, s,
            self.extra.position() if order is None else order, mode))

    def select_human_inputs(self):
        """Metadata wins; unknown singleton sessions use same-tool/day rolling bursts.

        A session must contain exactly one candidate input across the observed
        period. Select the union of inclusive 3600-second windows of >=20 such
        sessions; never combine tools, Korean calendar days, or known UI inputs.
        """
        self.pending_habits = [(source, t, text, s, order, mode or (s or {}).get('_input_mode') or (
            'delegated' if (s or {}).get('kind') in ('exec', 'subagent') else
            'interactive' if (s or {}).get('kind') == 'interactive' else None))
            for source, t, text, s, order, mode in self.pending_habits]
        counts = C.Counter(row[3]['id'] for row in self.pending_habits
                           if row[3] is not None and row[5] != 'delegated')
        buckets = C.defaultdict(list)
        for _, t, _, s, _, mode in self.pending_habits:
            if s is not None and mode is None and counts[s['id']] == 1:
                buckets[(s['tool'], t.date())].append((t.timestamp(), s['id']))
        burst = set()
        for rows in buckets.values():
            rows.sort()
            left = 0
            # Difference marks avoid quadratic work for large simultaneous batches.
            marks = [0] * (len(rows) + 1)
            for right, (ts, _) in enumerate(rows):
                while ts - rows[left][0] > 3600:
                    left += 1
                if right - left + 1 >= 20:
                    marks[left] += 1
                    marks[right + 1] -= 1
            active = 0
            for i, (_, sid) in enumerate(rows):
                active += marks[i]
                if active:
                    burst.add(sid)
        pending, self.pending_habits = self.pending_habits, []
        for source, t, text, s, order, mode in pending:
            reason = 'metadata' if mode == 'delegated' else 'singleton_burst' if s is not None and s['id'] in burst else None
            if reason:
                self.delegated_inputs_excluded[s['tool']] += 1
                self.delegated_input_reasons[s['tool']][reason] += 1
            else:
                self._record_habit(source, t, text, s, order)

    def _record_habit(self, source, t, text, s=None, order=None):
        if s is not None:
            self.classify_prompt(s, t, text)
            self.extra.prompt(s, t, text, emotion_signals(text), order)
            self.human_prompts_daily[t.date().isoformat()][s['tool']] += 1
        p = self.prompt_stats[source]
        p['count'] += 1
        p['total_chars'] += len(text)
        p['max_chars'] = max(p['max_chars'], len(text))
        korean = bool(re.search('[가-힣]', text))
        p['korean' if korean else 'non_korean'] += 1
        month = t.strftime('%Y-%m')
        p['thanks_monthly'][month] += len(THANK.findall(text))
        p['frustration_monthly'][month] += len(FRUSTRATED.findall(text))
        p['weekday_hour'][t.weekday()][t.hour] += 1
        # Natural-language lines only. Latin words limited to a neutral vocabulary;
        # Korean words require >= 3 separate prompts to enter final top 30.
        safe_latin = set('code test tests build update fix design model tool tools file files project data api python javascript typescript css html git commit review deploy server client image images search browser skill skills claude codex gemini grok goose agent agents prompt prompts ui ux app web windows wsl mac linux json markdown'.split())
        seen = set()
        fenced = False
        for line in text.splitlines():
            if line.lstrip().startswith('```'):
                fenced = not fenced
                continue
            if fenced or len(line) > 500 or re.search(r'https?://|[/\\]|@|[{};=<>]|\b(?:import|const|def|class)\b', line):
                continue
            for raw in line.split():
                w = raw.strip('.,!?"\'()[]:…·').lower()
                if w in STOP or len(w) < 2 or len(w) > 16:
                    continue
                if w not in SAFE_KOREAN_WORDS and w not in safe_latin:
                    continue
                if re.search(r'(?:님|씨|군|양)$', w):
                    continue
                self.words[w] += 1
                seen.add(w)
        self.word_prompt_frequency.update(seen)

    def prompt(self, s, t, text, habit_source=None, order=None, input_mode=None):
        if self.session_excluded(s, t) or not in_period(t):
            return
        s['prompt_count'] += 1
        self.day(t, s['tool'])['prompts'] += 1
        if habit_source or input_mode == 'delegated' or s.get('kind') in ('exec', 'subagent'):
            self.habit(habit_source or s['tool'], t, text, s, order, input_mode)

    def classify_prompt(self, s, t, text):
        scores = topic_scores(text)
        ss = self.classification_sessions.setdefault(s['id'], {
            'tool': s['tool'], 'project': s['project'], 'scores': C.Counter()})
        if s['project'] != 'unknown':
            ss['project'] = s['project']
        ss['scores'].update(scores)
        self.classification_records.append((s['id'], t, scores, emotion_signals(text)))

    def classification_output(self):
        categories = {k: {'label': label, 'prompt_count': 0, 'primary_prompt_count': 0,
            'session_count': 0, 'monthly': {}, 'by_tool': C.Counter(), 'by_project': C.Counter()}
            for k, label in TOPIC_LABELS.items()}
        topics = {'schema_version': 1, 'prompt_count': len(self.classification_records),
            'session_count': len(self.classification_sessions), 'categories': categories,
            'monthly': C.Counter(), 'by_tool': C.Counter(), 'context_prompt_count': 0,
            'scope': 'human prompts; Claude history supplement; excludes delegated/exec/subagent prompts',
            'session_basis': 'one primary topic by prompt majority; history without session ID uses project/day surrogate'}
        emotions = {'schema_version': 1, 'prompt_count': len(self.classification_records),
            'monthly': C.Counter(), 'hourly': C.Counter(), 'by_tool': C.Counter(),
            'signals': {k: {'prompt_count': 0, 'monthly': C.Counter(), 'hourly': C.Counter(),
                'by_tool': C.Counter(), 'daily': C.Counter()} for k in EMOTION_RULES}}
        contexts, metadata_contexts = {}, {}
        for sid, ss in self.classification_sessions.items():
            # Metadata is a fallback only; a coding-heavy session must not erase
            # an explicit shopping/counseling/music request in the same session.
            actual = self.sessions.get(sid, {})
            if actual.get('project', 'unknown') != 'unknown':
                ss['project'] = actual['project']
            ts, es = self.classification_tools[sid], self.classification_extensions[sid]
            ctx = C.Counter()
            if sum(v for k, v in ts.items() if any(w in k.lower() for w in
                    ('edit', 'write', 'apply_patch', 'patch_file'))) / max(1, sum(ts.values())) >= .15:
                ctx['code'] = 1
            if any(any(w in k.lower() for w in ('websearch', 'web_search', 'search_query', 'webfetch', 'web_fetch', 'browse')) for k in ts):
                ctx['research'] = 1
            if any(es[e] for e in ('.css', '.scss', '.sass', '.tsx', '.jsx', '.vue', '.svelte', '.html')):
                ctx['ui_design'] = 1
            if any(es[e] for e in ('.py', '.js', '.ts', '.rs', '.go', '.java', '.cpp', '.c', '.swift', '.sh')):
                ctx['code'] = 1
            if any(es[e] for e in ('.md', '.rst', '.txt', '.docx')):
                ctx['writing_docs'] = 1
            if any(es[e] for e in ('.glsl', '.frag', '.vert', '.blend', '.unity', '.gd')):
                ctx['motion_media_game'] = 1
            if ss['project'] != 'unknown':
                ctx.update({k: 1 for k, v in topic_scores(ss['project'].replace('-', ' ').replace('_', ' ')).items() if v})
            metadata_contexts[sid] = ctx.copy()
            lexical = primary_topic(ss['scores'])
            if lexical != 'other':
                ctx[lexical] += 1
            contexts[sid] = ctx
        primaries = C.defaultdict(C.Counter)
        # Uniform, deterministic sample of numeric records. No real text stored.
        sample_indices = set(random.Random(20261129).sample(range(len(self.classification_records)),
                             min(200, len(self.classification_records))))
        quality = {'sample_count': len(sample_indices), 'seed': 20261129,
            'other_count': 0, 'keyword_only_other_count': 0, 'context_count': 0,
            'categories': {k: {'assigned_count': 0, 'keyword_supported_count': 0,
                'primary_count': 0, 'keyword_primary_agreement_count': 0,
                'context_comparable_count': 0, 'context_primary_agreement_count': 0} for k in TOPIC_LABELS}}
        for ix, (sid, t, scores, signals) in enumerate(self.classification_records):
            ss, ctx = self.classification_sessions[sid], contexts[sid]
            lexical = primary_topic(scores)
            use_context = lexical == 'other' and bool(ctx)
            assigned = [k for k, v in scores.items() if v] or ([primary_topic(ctx)] if ctx else ['other'])
            primary = primary_topic(scores) if lexical != 'other' else primary_topic(ctx)
            month, day, hour, tool = t.strftime('%Y-%m'), t.date().isoformat(), str(t.hour), ss['tool']
            primaries[sid][primary] += 1
            topics['monthly'][month] += 1
            topics['by_tool'][tool] += 1
            topics['context_prompt_count'] += use_context
            for k in assigned:
                z = categories[k]
                z['prompt_count'] += 1
                z['primary_prompt_count'] += k == primary
                m = z['monthly'].setdefault(month, {'prompt_count': 0, 'primary_prompt_count': 0})
                m['prompt_count'] += 1
                m['primary_prompt_count'] += k == primary
                z['by_tool'][tool] += 1
                z['by_project'][ss['project']] += 1
            for dimension, key in (('monthly', month), ('hourly', hour), ('by_tool', tool)):
                emotions[dimension][key] += 1
            for k, present in signals.items():
                if not present:
                    continue
                z = emotions['signals'][k]
                z['prompt_count'] += 1
                for dimension, key in (('monthly', month), ('daily', day), ('hourly', hour), ('by_tool', tool)):
                    z[dimension][key] += 1
            if ix in sample_indices:
                quality['other_count'] += primary == 'other'
                quality['keyword_only_other_count'] += lexical == 'other'
                quality['context_count'] += use_context
                for k in assigned:
                    q = quality['categories'][k]
                    q['assigned_count'] += 1
                    q['keyword_supported_count'] += scores.get(k, 0) > 0
                    if k == primary:
                        q['primary_count'] += 1
                        q['keyword_primary_agreement_count'] += lexical == primary and lexical != 'other'
                        metadata = metadata_contexts[sid]
                        q['context_comparable_count'] += bool(metadata)
                        q['context_primary_agreement_count'] += bool(metadata) and primary_topic(metadata) == primary
        for counts in primaries.values():
            categories[primary_topic(counts)]['session_count'] += 1
        quality['other_ratio'] = ratio(quality['other_count'], quality['sample_count'])
        quality['keyword_only_other_ratio'] = ratio(quality['keyword_only_other_count'], quality['sample_count'])
        for q in quality['categories'].values():
            q['keyword_support_ratio'] = ratio(q['keyword_supported_count'], q['assigned_count'])
            q['keyword_primary_agreement_ratio'] = ratio(q['keyword_primary_agreement_count'], q['primary_count'])
            q['context_primary_agreement_ratio'] = ratio(q['context_primary_agreement_count'], q['context_comparable_count'])
        quality['basis'] = 'keyword support and independent metadata primary agreement; not human-labeled accuracy'
        topics['quality'] = quality
        topics['context_prompt_ratio'] = ratio(topics['context_prompt_count'], topics['prompt_count'])
        return finish_classification(topics, emotions)

    def call(self, s, tool, args=None, call_id=None, t=None):
        if self.session_excluded(s, t):
            return
        st = self.calls.setdefault(s['tool'], {'names': C.Counter(), 'mcp_servers': C.Counter(),
            'command_first_words': C.Counter(), 'skills': C.Counter(), 'agent_types': C.Counter(), 'task_agent_calls': 0,
            'edited_extensions': C.Counter(), '_edited_files': set()})
        tool = name(tool)
        st['names'][tool] += 1
        self.classification_tools[s['id']][tool] += 1
        if tool.startswith('mcp__'):
            st['mcp_servers'][name(tool.split('__')[1])] += 1
        if tool in ('Task', 'Agent', 'spawn_agent', 'functions.spawn_agent'):
            st['task_agent_calls'] += 1
        if not isinstance(args, dict):
            return
        if tool in ('Task', 'Agent', 'spawn_agent', 'functions.spawn_agent', 'collaboration.spawn_agent'):
            role = args.get('subagent_type') or args.get('agent_type')
            if isinstance(role, str) and re.fullmatch(r'[\w .:-]{1,100}', role) and '@' not in role:
                st['agent_types'][role] += 1
            if s['tool'] == 'claude' and tool in ('Task', 'Agent'):
                self.extra.agent(s, t, name(role, 'unknown'))
        if tool in ('Skill', 'skill'):
            # Skill arguments may contain free text; retain the first skill identifier.
            skill = str(args.get('skill', '')).split(maxsplit=1)
            if skill and re.fullmatch(r'[\w:.-]{1,100}', skill[0]):
                st['skills'][skill[0]] += 1
        if tool == 'Bash' or any(x in tool.lower() for x in ('exec_command', 'shell_command', 'shell', 'run_command')):
            command = args.get('command', args.get('cmd', args.get('CommandLine')))
            if isinstance(command, list):
                command = ' '.join(str(x) for x in command)
            word = first_command(command)
            if word:
                st['command_first_words'][word] += 1
        if tool in ('Edit', 'Write', 'MultiEdit') or any(w in tool.lower() for w in ('edit_file', 'write_file', 'patch_file', 'apply_patch')):
            path = args.get('file_path', args.get('path'))
            patch = args.get('patch', args.get('input', ''))
            if not path and isinstance(patch, str):
                for patched in re.findall(r'^\*\*\* (?:Update|Add|Delete) File: (.+)$', patch, re.M):
                    suffix = Path(patched).suffix.lower()
                    if re.fullmatch(r'\.[a-z0-9]{1,12}', suffix):
                        self.classification_extensions[s['id']][suffix] += 1
            if isinstance(path, str):
                suffix = Path(path.replace('\\', '/')).suffix.lower()
                ext = suffix if re.fullmatch(r'\.[a-z0-9]{1,12}', suffix) else '(none)'
                st['edited_extensions'][ext] += 1
                self.classification_extensions[s['id']][ext] += 1
                self.project_ext[s['project']][ext] += 1
                normalized = path if re.match(r'^(?:/|[A-Za-z]:)', path) else s.get('_cwd', '') + '/' + path
                st['_edited_files'].add(digest(normalized))

    def parse_claude(self):
        self.prepare_exclusions()
        cov = self.coverage_for('claude_projects', '.claude/projects')
        responses = {}
        seen_messages = set()
        seen_tools = set()
        seen_system = set()
        branch = C.Counter()
        extras = C.Counter()
        files = safe_files(self.home / '.claude/projects', '*.jsonl')
        for ix, f in enumerate(files):
            if ix % 50 == 0:
                print('claude files', ix, '/', len(files), flush=True)
            sidepath = 'subagents' in f.parts
            for r in self.rows(f, cov):
                t = stamp(r.get('timestamp'))
                rawid = r.get('sessionId') or f.stem
                if self.excluded(digest('claude:' + str(rawid)), t, r.get('cwd')):
                    continue
                self.touch(cov, t)
                if not in_period(t):
                    continue
                typ = r.get('type')
                side = sidepath or bool(r.get('isSidechain'))
                rawid = r.get('sessionId') or f.stem
                s = self.session('claude', rawid, r.get('cwd', 'unknown'))
                s['_cwd'] = r.get('cwd', s.get('_cwd', ''))
                s.setdefault('_sidechain_agents', set())
                if side:
                    s['_sidechain_agents'].add(digest(r.get('agentId') or f.stem))
                if typ == 'assistant':
                    m = r.get('message') or {}
                    if r.get('isApiErrorMessage') and 'limit' in text_content(m.get('content')).lower():
                        error_key = r.get('uuid') or digest(str(rawid) + str(t) + 'error')
                        if error_key not in seen_system:
                            seen_system.add(error_key)
                            extras['explicit_limit_error_messages'] += 1
                    if m.get('model') == '<synthetic>':
                        extras['synthetic_lines_excluded'] += 1
                        continue
                    key = (m.get('id') or r.get('uuid') or digest(json.dumps(m)), r.get('requestId'))
                    if claude_input_mode(r, side) != 'delegated':
                        self.observe_ai(s, t, m.get('model'),
                            [b.get('name') for b in m.get('content') or [] if isinstance(b, dict) and b.get('type') == 'tool_use'], key)
                    u = tokens(m.get('usage') or {}, 'claude')
                    if key in responses:
                        cov['deduplicated_lines'] += 1
                        old = responses[key]
                        # Later content blocks can contain more complete usage.
                        if old[3] != u:
                            extras['response_usage_variations'] += 1
                        old[3].update({k: max(old[3][k], u[k]) for k in FIELDS})
                    else:
                        responses[key] = [s['id'], t, m.get('model', 'unknown(claude)'), u, side]
                        self.message(s, t)
                        if r.get('gitBranch'):
                            bname = r['gitBranch']
                            if isinstance(bname, str) and re.fullmatch(r'[\w./+()-]{1,160}', bname):
                                branch[bname] += 1
                    for i, b in enumerate(m.get('content') or []):
                        if not isinstance(b, dict) or b.get('type') != 'tool_use':
                            continue
                        tk = b.get('id') or digest(str(key) + ':' + str(i) + ':' + str(b.get('name')))
                        if tk not in seen_tools:
                            seen_tools.add(tk)
                            self.call(s, b.get('name'), b.get('input'), t=t)
                elif typ == 'user':
                    key = r.get('uuid') or digest(str(rawid) + str(t) + json.dumps(r.get('message')))
                    if key in seen_messages:
                        cov['deduplicated_lines'] += 1
                        continue
                    seen_messages.add(key)
                    self.message(s, t)
                    m = r.get('message') or {}
                    content = m.get('content')
                    txt = text_content(content)
                    if txt.lstrip().startswith('[Request interrupted'):
                        extras['interrupts'] += 1
                        continue
                    if r.get('isCompactSummary'):
                        extras['compact_summaries'] += 1
                        continue
                    if r.get('isMeta') or (isinstance(content, list) and any(isinstance(b, dict) and b.get('type') == 'tool_result' for b in content)):
                        continue
                    if not human_text(txt):
                        continue
                    # Sidechains and explicit SDK/agent origins are not human habits.
                    mode = claude_input_mode(r, side)
                    delegated = mode == 'delegated'
                    self.prompt(s, t, txt, 'claude_projects', input_mode=mode)
                    extras['sidechain_prompts' if side else 'main_prompts'] += 1
                    if not delegated:
                        self.claude_prompt_matches[(str(rawid), digest(txt))].append(t.timestamp())
                    else:
                        self.claude_delegated_matches[(str(rawid), digest(txt))].append(t.timestamp())
                elif typ == 'system':
                    key = r.get('uuid') or digest(str(rawid) + str(t) + str(r.get('subtype')))
                    if key in seen_system:
                        cov['deduplicated_lines'] += 1
                        continue
                    seen_system.add(key)
                    if r.get('subtype') in ('compact_boundary', 'microcompact_boundary'):
                        extras['compact_boundaries'] += 1
                    if r.get('isApiErrorMessage') or r.get('subtype') in ('api_error', 'error'):
                        err = r.get('error') or ''
                        err = err.get('message', '') if isinstance(err, dict) else err
                        txt = (str(r.get('content', '')) + ' ' + str(err) + ' ' +
                               text_content((r.get('message') or {}).get('content'))).lower()
                        if 'limit' in txt:
                            extras['explicit_limit_error_messages'] += 1
        for sid, t, model, u, side in responses.values():
            self.usage(self.sessions[sid], t, model, u)
            if side:
                extras['sidechain_responses'] += 1
                for k in FIELDS:
                    extras['sidechain_' + k] += u[k]
        for k in ('interrupts', 'compact_summaries', 'compact_boundaries', 'explicit_limit_error_messages',
                  'main_prompts', 'sidechain_prompts', 'sidechain_responses'):
            extras.setdefault(k, 0)
        self.claude_extras = dict(extras)
        self.claude_branches = branch
        self.finished_sources.append('claude_projects')

    def parse_history(self, tool):
        self.prepare_exclusions()
        rel = '.' + tool + '/history.jsonl'
        cov = self.coverage_for(tool + '_history', rel)
        out = {'count': 0, 'daily': C.Counter(), 'projects': C.Counter(), 'habits_overlap_excluded': 0}
        self.histories[tool] = out
        p = self.home / rel
        if not p.exists() or blocked(p):
            return
        seen = set()
        for r in self.rows(p, cov):
            t = stamp(r.get('timestamp') if tool == 'claude' else r.get('ts'))
            if in_period(t) and self.excluded(digest(tool + ':' + self.history_rawid(r, t)),
                                             t, r.get('project', r.get('cwd'))):
                continue
            self.touch(cov, t)
            if not in_period(t):
                continue
            txt = r.get('display', '') if tool == 'claude' else r.get('text', '')
            if not isinstance(txt, str):
                continue
            sid = r.get('sessionId', r.get('session_id', ''))
            key = (str(sid), t.timestamp(), digest(txt))
            if key in seen:
                cov['deduplicated_lines'] += 1
                continue
            seen.add(key)
            if not human_text(txt):
                continue
            out['count'] += 1
            out['daily'][t.date().isoformat()] += 1
            if tool == 'claude':
                out['projects'][project(r.get('project'))] += 1
                if any(abs(x - t.timestamp()) <= 120 for x in self.claude_delegated_matches.get((str(sid), digest(txt)), ())):
                    out.setdefault('delegated_history_excluded', 0)
                    out['delegated_history_excluded'] += 1
                    continue
                matches = self.claude_prompt_matches.get((str(sid), digest(txt)), [])
                hit = next((i for i, x in enumerate(matches) if abs(x - t.timestamp()) <= 120), None)
                if hit is not None:
                    matches.pop(hit)
                    out['habits_overlap_excluded'] += 1
                else:
                    # Share real Claude IDs with projects without inventing
                    # usage sessions for history-only observations.
                    history_project = project(r.get('project'))
                    rawid = self.history_rawid(r, t)
                    hs = {'id': digest('claude:' + rawid), 'tool': 'claude', 'project': history_project,
                          '_project_name': project_basename(r.get('project'))}
                    self.habit('claude_history_only', t, txt, hs)
        self.finished_sources.append(tool + '_history')

    def parse_codex(self):
        self.prepare_exclusions()
        cov = self.coverage_for('codex_sessions', '.codex/sessions')
        files = safe_files(self.home / '.codex/sessions', 'rollout-*.jsonl')
        for ix, f in enumerate(files):
            if ix % 100 == 0:
                print('codex files', ix, '/', len(files), flush=True)
            model = 'unknown(codex)'
            previous = {}
            first_total = None
            method_sums = {k: C.Counter() for k in ('selected', 'total_difference', 'legacy_reset')}
            method_counts = C.Counter()
            last_total = {}
            delta_sum = C.Counter()
            s = None
            kind = 'unknown'
            seen_calls = set()
            seen_response = set()
            seen_user_events = set()
            event_prompt_signatures = C.Counter()
            fallback_prompts = []
            for r in self.rows(f, cov):
                typ = r.get('type')
                p = r.get('payload') or {}
                t = stamp(r.get('timestamp'))
                if self.excluded(digest('codex:' + str(f.relative_to(self.home / '.codex/sessions'))), t):
                    continue
                self.touch(cov, t)
                if typ == 'session_meta':
                    src = p.get('source')
                    origin = str(p.get('originator', '')).lower()
                    kind = 'subagent' if isinstance(src, dict) and 'subagent' in src else (
                        'exec' if src == 'exec' or 'exec' in origin else (
                        'interactive' if src in ('cli', 'vscode', 'app', 'desktop', 'tui') or 'desktop' in origin or 'vscode' in origin else 'unknown'))
                    s = self.session('codex', str(f.relative_to(self.home / '.codex/sessions')),
                                     p.get('cwd', 'unknown'), kind)
                    s['_cwd'] = p.get('cwd', '')
                    # Metadata ids can identify inherited history rather than this
                    # rollout. Filename UUID distinguishes real branched sessions.
                    file_uuid = re.search(r'([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$', f.stem, re.I)
                    if file_uuid:
                        s['canonical_session_id'] = digest('codex:' + file_uuid.group(1).lower())
                    self.diagnostics['codex_kind_' + kind] += 1
                    continue
                if s is None:
                    s = self.session('codex', str(f.relative_to(self.home / '.codex/sessions')))
                if typ == 'turn_context':
                    model = p.get('model') or (p.get('collaboration_mode') or {}).get('settings', {}).get('model') or model
                    if s['project'] == 'unknown' and p.get('cwd'):
                        s['project'] = project(p['cwd'])
                if typ == 'event_msg' and p.get('type') == 'token_count':
                    info = p.get('info') or {}
                    u = info.get('total_token_usage')
                    last = info.get('last_token_usage')
                    if not isinstance(u, dict) and not isinstance(last, dict):
                        continue
                    if isinstance(u, dict):
                        self.diagnostics['codex_raw_usage_records'] += 1
                        self.diagnostics['codex_raw_input_plus_output_equals_total'] += (
                            integer(u.get('input_tokens')) + integer(u.get('output_tokens')) == integer(u.get('total_tokens')))
                        self.diagnostics['codex_raw_cached_le_input'] += integer(u.get('cached_input_tokens')) <= integer(u.get('input_tokens'))
                        if first_total is None:
                            first_total = dict(u)
                        if u == previous:
                            cov['deduplicated_lines'] += 1
                            if in_period(t):
                                method_counts['consecutive_snapshot_duplicates'] += 1
                            continue
                        delta = cumulative_delta(u, previous)
                        legacy = legacy_cumulative_delta(u, previous)
                        decreases = [k for k in u if isinstance(u[k], (int, float))
                                     and integer(u[k]) < integer(previous.get(k))]
                        if decreases and in_period(t):
                            reset = counter_near_zero_reset(u, previous)
                            self.diagnostics['codex_near_zero_resets' if reset else 'codex_decreases_ignored_as_resets'] += 1
                            self.counter_anomalies.append({'session': s['id'], 'tool': 'codex',
                                'timestamp': t.isoformat(), 'type': 'near_zero_reset' if reset else 'counter_decrease',
                                'fields': decreases, 'previous': dict(previous), 'current': dict(u)})
                        previous = dict(u)
                        last_total = dict(u)
                    else:
                        delta, legacy = {}, {}
                    selected = last if isinstance(last, dict) else delta
                    if in_period(t):
                        method_counts['last_usage_events' if isinstance(last, dict) else 'total_fallback_events'] += 1
                        for label, raw in [('selected', selected), ('total_difference', delta), ('legacy_reset', legacy)]:
                            method_sums[label].update(raw)
                        delta_sum.update(selected)
                        normalized = tokens(selected, 'codex')
                        if normalized['input_noncache'] < 0:
                            self.diagnostics['codex_delta_cache_gt_input'] += 1
                            self.diagnostics['codex_negative_noncache_correction_tokens'] -= normalized['input_noncache']
                            self.counter_anomalies.append({'session': s['id'], 'tool': 'codex',
                                'timestamp': t.isoformat(), 'type': 'cache_exceeds_input',
                                'input_delta_including_cache': selected.get('input_tokens', 0),
                                'cache_read_delta': selected.get('cached_input_tokens', 0),
                                'input_noncache_adjustment': normalized['input_noncache']})
                        if any(selected.values()):
                            self.usage(s, t, model, normalized, 1)
                    continue
                if not in_period(t):
                    continue
                if typ == 'event_msg' and p.get('type') == 'user_message':
                    txt = p.get('message', '')
                    if not isinstance(txt, str):
                        continue
                    key = (r.get('ordinal'), t.timestamp(), digest(txt))
                    if key in seen_user_events:
                        cov['deduplicated_lines'] += 1
                        continue
                    seen_user_events.add(key)
                    event_prompt_signatures[digest(txt)] += 1
                    self.message(s, t)
                    if human_text(txt):
                        self.prompt(s, t, txt, 'codex_interactive' if kind == 'interactive' else 'codex_unknown')
                elif typ == 'response_item':
                    pt = p.get('type')
                    if pt == 'message':
                        txt = text_content(p.get('content'))
                        if p.get('role') == 'user' and human_text(txt):
                            fallback_prompts.append((t, txt, self.extra.position()))
                        elif p.get('role') == 'assistant':
                            key = p.get('id') or (r.get('ordinal'), t.timestamp(), digest(txt))
                            if key not in seen_response:
                                seen_response.add(key)
                                self.message(s, t)
                                self.observe_ai(s, t, p.get('model') or model)
                    elif pt in ('function_call', 'custom_tool_call'):
                        key = p.get('call_id') or digest(str(p))
                        if key in seen_calls:
                            cov['deduplicated_lines'] += 1
                            continue
                        seen_calls.add(key)
                        self.message(s, t)
                        try:
                            args = json.loads(p.get('arguments', '{}'))
                        except (ValueError, TypeError):
                            args = {}
                        if pt == 'custom_tool_call':
                            args = {'input': p.get('input', '')}
                        self.call(s, p.get('name'), args, t=t)
                        self.observe_ai(s, t, p.get('model') or model, [p.get('name')])
                    elif pt in ('function_call_output', 'custom_tool_call_output'):
                        self.message(s, t)
                elif typ == 'event_msg' and p.get('type') == 'turn_aborted':
                    self.diagnostics['codex_interrupts'] += 1
                elif typ == 'compacted':
                    self.diagnostics['codex_compactions'] += 1
            # event_msg is authoritative; only use response_item when no matching event.
            for t, txt, order in fallback_prompts:
                sig = digest(txt)
                if event_prompt_signatures[sig]:
                    event_prompt_signatures[sig] -= 1
                    self.diagnostics['codex_prompt_mirror_records_excluded'] += 1
                else:
                    self.message(s, t)
                    self.prompt(s, t, txt, 'codex_interactive' if kind == 'interactive' else 'codex_unknown', order)
            if s is not None:
                s['reported_last_cumulative_tokens'] = tokens(last_total, 'codex')
                s['reported_last_total_tokens'] = integer(last_total.get('total_tokens'))
                if any(method_counts.values()):
                    self.codex_comparison.append({'session': s['id'], 'event_counts': dict(method_counts),
                        **{label: tokens(raw, 'codex') for label, raw in method_sums.items()}})
                self.codex_totals.append({'session': s['id'], 'last': tokens(last_total, 'codex'),
                    'period_deltas': tokens(delta_sum, 'codex')})
        self.finished_sources.append('codex_sessions')

    def agy_db_models(self, rawid):
        """Read copied DB; join step metadata's generation reference to gen_metadata.

        gen_metadata.idx is NOT a step index. metadata field 20 subfield 3 is
        the reference (protobuf default zero when absent), verified against the
        exact usage metadata bytes on both sides of the join.
        """
        if rawid in self.agy_db_cache:
            return self.agy_db_cache[rawid]
        result = {}
        db = self.home / '.gemini/antigravity-cli/conversations' / (rawid + '.db')
        cov = self.coverage['agy_databases']
        if db.exists() and not blocked(db) and not db.is_symlink():
            tmp = Path(__file__).resolve().parent / 'tmp'
            tmp.mkdir(exist_ok=True)
            dest = tmp / ('agy-' + digest(rawid) + '.db')
            try:
                shutil.copyfile(db, dest)
                for suffix in ('-wal', '-shm'):
                    extra = Path(str(db) + suffix)
                    if extra.exists():
                        shutil.copyfile(extra, Path(str(dest) + suffix))
                cov['files_read'] += 1
                conn = sqlite3.connect(str(dest))
                try:
                    generations = {}
                    for idx, blob in conn.execute('SELECT idx, data FROM gen_metadata'):
                        cov['records_read'] += 1
                        fields = protobuf_fields(blob)
                        inner = protobuf_fields(fields.get(1, [b''])[0])
                        v = inner.get(19, [b''])[0]
                        if isinstance(v, bytes) and MODEL_RE.fullmatch(v) and not v.startswith(b'MODEL_'):
                            generations[idx] = (v.decode('ascii'), inner.get(4, [None])[0])
                    for idx, blob in conn.execute('SELECT idx, metadata FROM steps'):
                        metadata = protobuf_fields(blob)
                        ref = protobuf_fields(metadata.get(20, [b''])[0]).get(3, [0])[0]
                        model_usage = generations.get(ref)
                        step_usage = metadata.get(9, [None])[0]
                        if model_usage and step_usage is not None and step_usage == model_usage[1]:
                            result[idx] = model_usage[0]
                finally:
                    conn.close()
            except (OSError, sqlite3.Error, ValueError):
                cov['read_errors'] += 1
            finally:
                for suffix in ('', '-wal', '-shm', '-journal'):
                    Path(str(dest) + suffix).unlink(missing_ok=True)
        self.agy_db_cache[rawid] = result
        return result

    def parse_agy(self):
        self.prepare_exclusions()
        root = self.home / '.gemini/antigravity-cli/brain'
        cov = self.coverage_for('agy_transcripts', '.gemini/antigravity-cli/brain')
        self.coverage_for('agy_databases', '.gemini/antigravity-cli/conversations')
        if not root.exists():
            return
        for folder in sorted(root.iterdir()):
            if not folder.is_dir() or folder.is_symlink():
                continue
            logs = folder / '.system_generated/logs'
            main = logs / 'transcript.jsonl'
            full = logs / 'transcript_full.jsonl'
            sources = [p for p in (main, full) if p.exists()]
            # Chunks are alternative snapshots. Read only if neither snapshot exists.
            chunks = safe_files(logs / 'chunks', '*.jsonl')
            if sources:
                cov['alternative_chunk_files_skipped'] = cov.get('alternative_chunk_files_skipped', 0) + len(chunks)
            else:
                sources = chunks
            records = {}
            for f in sources:
                if blocked(f) or f.is_symlink():
                    continue
                for r in self.rows(f, cov):
                    t = stamp(r.get('created_at'))
                    if self.excluded(digest('agy:' + folder.name), t):
                        continue
                    self.touch(cov, t)
                    if not in_period(t):
                        continue
                    key = (r.get('step_index'), r.get('type'), r.get('created_at'))
                    if key in records:
                        cov['deduplicated_lines'] += 1
                        # full may supply model/usage omitted in compact transcript.
                        records[key].update({k: v for k, v in r.items() if v is not None})
                    else:
                        records[key] = r
            for r in records.values():
                t = stamp(r.get('created_at'))
                s = self.session('agy', folder.name, r.get('cwd', r.get('project', 'unknown')))
                self.message(s, t)
                if r.get('type') == 'USER_INPUT':
                    txt = text_content(r.get('content'))
                    if human_text(txt):
                        self.prompt(s, t, txt, 'agy')
                elif r.get('type') == 'PLANNER_RESPONSE':
                    self.diagnostics['agy_cache_gt_noncache_input_records'] += integer(r.get('cache_read_tokens')) > integer(r.get('input_tokens'))
                    model = r.get('model')
                    if not model:
                        model = self.agy_db_models(folder.name).get(r.get('step_index'), 'unknown(agy)')
                        self.diagnostics['agy_db_model_recovered' if model != 'unknown(agy)' else 'agy_model_unknown_responses'] += 1
                    self.usage(s, t, model, tokens(r, 'agy'))
                    if 'input_tokens' not in r:
                        self.diagnostics['agy_responses_without_usage'] += 1
                    for c in r.get('tool_calls') or []:
                        self.call(s, c.get('name'), c.get('args'), t=t)
        self.finished_sources.append('agy')

    def parse_grok(self):
        self.prepare_exclusions()
        root = self.home / '.grok/sessions'
        cov = self.coverage_for('grok', '.grok/sessions')
        for f in safe_files(root, 'summary.json'):
            try:
                with f.open('rb') as inp:
                    r = json.load(inp)
                cov['files_read'] += 1
                cov['records_read'] += 1
            except (OSError, ValueError):
                cov['broken_lines'] += 1
                continue
            rawid = (r.get('info') or {}).get('id', f.parent.name)
            sid = digest('grok:' + str(rawid))
            if self.excluded(sid):
                # Updates can be in-period even if summary dates are not.
                for field in ('created_at', 'updated_at'):
                    self.excluded(sid, stamp(r.get(field)))
                up = f.parent / 'updates.jsonl'
                if up.exists() and not blocked(up):
                    for row in self.rows(up, cov):
                        self.excluded(sid, stamp(row.get('timestamp')))
                continue
            s = self.session('grok', rawid, (r.get('info') or {}).get('cwd', 'unknown'), 'unknown')
            if r.get('session_kind') == 'headless':
                s['_input_mode'] = 'delegated'
            elif r.get('session_kind') == 'interactive':
                s['_input_mode'] = 'interactive'
            model = r.get('current_model_id', 'unknown(grok)')
            seen = set()
            up = f.parent / 'updates.jsonl'
            if up.exists() and not blocked(up):
                for row in self.rows(up, cov):
                    t = stamp(row.get('timestamp'))
                    self.touch(cov, t)
                    if not in_period(t):
                        continue
                    p = row.get('params') or {}
                    u = p.get('update') or {}
                    eid = (p.get('_meta') or {}).get('eventId')
                    if eid and eid in seen:
                        cov['deduplicated_lines'] += 1
                        continue
                    if eid:
                        seen.add(eid)
                    typ = u.get('sessionUpdate')
                    if typ == 'turn_completed' and isinstance(u.get('usage'), dict):
                        # turn_completed identifies per-prompt usage, not session cumulative.
                        self.message(s, t)
                        usage = u['usage']
                        models = usage.get('modelUsage') or {model: usage}
                        for m, mu in models.items():
                            self.usage(s, t, m, tokens(mu, 'grok'), integer(mu.get('modelCalls', 1)))
                    elif typ == 'user_message_chunk':
                        self.message(s, t)
                        self.prompt(s, t, text_content(u.get('content', {}).get('text', '')), 'grok',
                                    input_mode=s.get('_input_mode'))
            if not s['_times']:
                for field in ('created_at', 'updated_at'):
                    t = stamp(r.get(field))
                    self.touch(cov, t)
                    if in_period(t):
                        self.message(s, t)
                self.diagnostics['grok_sessions_without_updates_in_period'] += 1
        self.finished_sources.append('grok')

    def parse_goose(self):
        self.prepare_exclusions()
        root = self.home / '.config/goose/sessions'
        cov = self.coverage_for('goose', '.config/goose/sessions')
        for f in safe_files(root, '*.jsonl'):
            s = None
            for r in self.rows(f, cov):
                t = stamp(r.get('created', r.get('timestamp')))
                if self.excluded(digest('goose:' + f.stem), t):
                    continue
                if s is None:
                    s = self.session('goose', f.stem)
                self.touch(cov, t)
                if not in_period(t):
                    continue
                self.message(s, t)
                if r.get('role') == 'user':
                    blocks = r.get('content') or []
                    txt = '\n'.join(b.get('Text', {}).get('text', '') for b in blocks if isinstance(b, dict))
                    if human_text(txt):
                        self.prompt(s, t, txt, 'goose')
                elif r.get('role') == 'assistant':
                    self.usage(s, t, r.get('model', 'unknown(goose)'), zero())
                    self.diagnostics['goose_responses_without_usage'] += 1
        self.finished_sources.append('goose')

    def finalize(self):
        self.select_human_inputs()
        topics, emotions = self.classification_output()
        extra = self.extra.output(self.sessions)
        # Drop sessions with no in-period events.
        self.sessions = {sid: s for sid, s in self.sessions.items() if s['_days'] or s['_times']}
        tools = {}
        models = {}
        projects = {}
        total = zero()
        for sid, day, model, u, responses in self.events:
            s = self.sessions[sid]
            for target, key in ((tools, s['tool']), (models, model), (projects, s['project'])):
                z = target.setdefault(key, {'tokens': zero(), 'responses': 0, '_sessions': set(),
                    '_days': set(), 'first_date': day, 'last_date': day})
                add(z['tokens'], u)
                z['responses'] += responses
                z['_sessions'].add(sid)
                z['_days'].add(day)
                z['first_date'] = min(z['first_date'], day)
                z['last_date'] = max(z['last_date'], day)
            toolmodels = tools[s['tool']].setdefault('models', {})
            m = toolmodels.setdefault(model, {'tokens': zero(), 'responses': 0, '_sessions': set(), '_days': set(), 'first_date': day, 'last_date': day})
            add(m['tokens'], u)
            m['responses'] += responses
            m['_sessions'].add(sid)
            m['_days'].add(day)
            m['first_date'] = min(m['first_date'], day)
            m['last_date'] = max(m['last_date'], day)
            add(total, u)
        for sid, s in self.sessions.items():
            for target, key in ((tools, s['tool']), (projects, s['project'])):
                z = target.setdefault(key, {'tokens': zero(), 'responses': 0, '_sessions': set(),
                    '_days': set(), 'first_date': min(s['_days']), 'last_date': max(s['_days'])})
                z['_sessions'].add(sid)
                z['_days'].update(s['_days'])
                z['first_date'] = min(z['first_date'], min(s['_days']))
                z['last_date'] = max(z['last_date'], max(s['_days']))
                z['prompts'] = z.get('prompts', 0) + s['prompt_count']
            times = sorted(set(s.pop('_times')))
            s['start'] = D.datetime.fromtimestamp(times[0], TZ).isoformat() if times else None
            s['end'] = D.datetime.fromtimestamp(times[-1], TZ).isoformat() if times else None
            s['active_seconds'] = round(sum(b - a for a, b in zip(times, times[1:]) if b - a <= 1800), 3)
            s['models'] = sorted(s.pop('_models'))
            s['activity_dates'] = sorted(s.pop('_days'))
            s['usage_days'] = len(s['activity_dates'])
            s['sidechain_agents'] = len(s.pop('_sidechain_agents', ()))
            s.pop('_input_mode', None)
            s.pop('_cwd', None)
            s.pop('_project_name', None)
        for p, z in projects.items():
            z['edited_extensions'] = dict(self.project_ext[p])
        for tool, z in self.calls.items():
            z['unique_edited_files'] = len(z.pop('_edited_files'))
            z['command_first_words'] = dict(z['command_first_words'].most_common(20))
        habits = {}
        combined = {'count': 0, 'total_chars': 0, 'max_chars': 0, 'korean': 0, 'non_korean': 0,
                    'thanks_monthly': C.Counter(), 'frustration_monthly': C.Counter(), 'weekday_hour': [[0]*24 for _ in range(7)]}
        for source, st in self.prompt_stats.items():
            for k in ('count', 'total_chars', 'korean', 'non_korean'):
                combined[k] += st[k]
            combined['max_chars'] = max(combined['max_chars'], st['max_chars'])
            for k in ('thanks_monthly', 'frustration_monthly'):
                combined[k].update(st[k])
            for d in range(7):
                for h in range(24):
                    combined['weekday_hour'][d][h] += st['weekday_hour'][d][h]
            habits[source] = self.habit_output(st)
        habits['combined'] = self.habit_output(combined)
        words = [{'word': w, 'count': n} for w, n in self.words.most_common()
                 if self.word_prompt_frequency[w] >= 3][:30]
        for day, ts in self.daily.items():
            for tool, st in ts.items():
                st['headline_tokens'] = sum(st['tokens'][k] for k in ('input_noncache', 'output', 'cache_write'))
                st['cache_read_tokens'] = st['tokens']['cache_read']
        validation = self.validate(total, tools, models, projects)
        validation['checks'].update(classification_checks(topics, emotions))
        validation['checks']['classification_equals_human_habits'] = topics['prompt_count'] == combined['count']
        validation['checks'].update(extra_checks(extra))
        validation['checks']['extra_equals_human_habits'] = extra['anger']['prompt_count'] == combined['count']
        validation['checks']['delegated_input_reasons_conserved'] = all(
            sum(self.delegated_input_reasons[tool].values()) == count
            for tool, count in self.delegated_inputs_excluded.items())
        validation['all_passed'] = all(validation['checks'].values())
        for target in (tools, models, projects):
            for z in target.values():
                self.clean_group(z)
        for ts in self.daily.values():
            for st in ts.values():
                st['sessions'] = len(st.pop('_sessions'))
                for md in st['models'].values():
                    md['sessions'] = len(md.pop('_sessions'))
        result = {'period': {'start': START.isoformat(), 'end_exclusive': END.isoformat(), 'timezone': 'Asia/Seoul'},
            'excluded': {'sessions': len(self.excluded_sessions)},
            'token_fields': list(FIELDS), 'coverage': self.coverage, 'totals': {'tokens': total,
            'sessions': len(self.sessions), 'responses': sum(s['response_count'] for s in self.sessions.values()),
            'prompts': sum(s['prompt_count'] for s in self.sessions.values())},
            'tools': tools, 'models': models, 'daily': dict(sorted(self.daily.items())),
            'sessions': sorted(self.sessions.values(), key=lambda s: s['start'] or ''),
            'projects': projects, 'tool_calls': self.calls, 'history_inputs': self.histories,
            'human_prompts_daily': dict(sorted(self.human_prompts_daily.items())),
            'delegated_inputs_excluded': dict(self.delegated_inputs_excluded),
            'delegated_input_reasons': dict(self.delegated_input_reasons),
            'human_input_selection_version': 3,
            'delegated_input_policy': {'metadata_first': True, 'unknown_singleton_window_seconds': 3600,
                'unknown_singleton_min_sessions': 20, 'same_tool_and_korean_day': True,
                'counts_include_previously_excluded_exec_and_subagents': True},
            'habits': habits, 'sensitive_words': words,
            'topics': topics, 'emotions': emotions,
            'extra': extra,
            'prompt_weekday_hour': habits['combined']['weekday_hour'],
            'model_first_use': {m: z['first_date'] for m, z in models.items()},
            'claude_details': getattr(self, 'claude_extras', {}),
            'claude_git_branches_top': dict(getattr(self, 'claude_branches', C.Counter()).most_common(20)),
            'diagnostics': dict(self.diagnostics), 'validation': validation,
            'counter_anomalies': self.counter_anomalies,
            'codex_usage_comparison': self.codex_comparison,
            'measurement_notes': {
                'reasoning_is_subset_of_output': True,
                'agy_reasoning_available': False, 'goose_tokens_available': False,
                'sensitive_words_use_neutral_vocabulary_allowlist': True,
                'codex_noncache_may_include_signed_counter_corrections': True,
                'session_tokens_are_period_deltas': False,
                'codex_usage_rule': 'last_token_usage preferred; consecutive total snapshots deduplicated; positive total differences fallback; near-zero resets only',
                'near_zero_reset_threshold': 'input+output <= max(16, min(1024, previous_input_plus_output * 0.01))',
                'codex_last_snapshot_is_reported_separately': True},
            'elapsed_seconds': round(time.monotonic() - self.started, 3), 'finished_sources': self.finished_sources}
        months, hydrated = read_monitors(self.home)
        stats_evidence = build_stats_evidence(read_stats_cache(self.home), result['daily'], result['period'])
        result['claude_backfill'] = build_backfill(months, hydrated, result['daily'],
            self.histories.get('claude', {}).get('daily', {}), result['period'], stats_evidence)
        result['claude_stats_cache_used'] = result['claude_backfill']['claude_stats_cache_used']
        result['claude_stats_cache_supplemented_range'] = result['claude_backfill']['stats_cache_supplemented_range']
        result['usage_scenarios'] = result['claude_backfill']['usage_scenarios']
        result['model_adoption'] = adoption_records(result['model_first_use'],
            result['claude_backfill']['model_first_observed'])
        result['intent_groups'] = extra['intent_groups']
        one_day_months = C.Counter({f'2026-{m:02}': 0 for m in range(1, 12)})
        one_day_months.update(z['first_date'][:7] for z in projects.values() if z['usage_days'] == 1)
        result['one_day_projects_by_month'] = dict(sorted(one_day_months.items()))
        extra['one_day_projects_by_month'] = result['one_day_projects_by_month']
        add_period_analysis(result, self.device)
        validation['checks'].update(comparison_checks(result))
        validation['checks']['human_prompt_daily_equals_habits'] = sum(
            sum(row.values()) for row in self.human_prompts_daily.values()) == combined['count']
        validation['checks']['excluded_names_absent'] = excluded_names_absent(result, self.exclude_projects)
        validation['checks'].update(backfill_checks(result['claude_backfill'], result['daily']))
        validation['all_passed'] = all(validation['checks'].values())
        return result

    @staticmethod
    def clean_group(z):
        z['sessions'] = len(z.pop('_sessions'))
        z['usage_days'] = len(z.pop('_days'))
        for m in z.get('models', {}).values():
            Parser.clean_group(m)

    @staticmethod
    def habit_output(st):
        return {'prompt_count': st['count'], 'mean_chars': round(st['total_chars'] / st['count'], 3) if st['count'] else 0,
            'max_chars': st['max_chars'], 'korean_prompt_count': st['korean'],
            'non_korean_prompt_count': st['non_korean'],
            'korean_ratio': round(st['korean'] / st['count'], 6) if st['count'] else 0,
            'thanks_monthly': dict(st['thanks_monthly']), 'frustration_monthly': dict(st['frustration_monthly']),
            'weekday_hour': st['weekday_hour']}

    def validate(self, total, tools, models, projects):
        sums = {}
        for label, groups in [('tools', tools), ('models', models), ('projects', projects),
                               ('sessions', self.sessions)]:
            z = zero()
            for v in groups.values():
                add(z, v['tokens'])
            sums[label] = z == total
        z = zero()
        for ts in self.daily.values():
            for v in ts.values():
                add(z, v['tokens'])
        sums['daily'] = z == total
        sums['tool_models'] = all(all(sum(m['tokens'][k] for m in v.get('models', {}).values()) == v['tokens'][k] for k in FIELDS) for v in tools.values())
        sums['daily_models'] = all(all(sum(m['tokens'][k] for m in v['models'].values()) == v['tokens'][k] for k in FIELDS) for ts in self.daily.values() for v in ts.values())
        sums['codex_delta_conversion'] = all(sum(s['period_deltas'][k] for s in self.codex_totals) == tools.get('codex', {'tokens': zero()})['tokens'][k] for k in FIELDS)
        anomalies = []
        for tool in tools:
            vals = {day: sum(ts[tool]['tokens'][k] for k in ('input_noncache', 'output', 'cache_write'))
                    for day, ts in self.daily.items() if tool in ts}
            positive = [v for v in vals.values() if v > 0]
            median = statistics.median(positive) if positive else 0
            for day, v in sorted(vals.items()):
                if median and v > median * 30:
                    ses = [s for s in self.sessions.values() if s['tool'] == tool and s['start'] and s['start'][:10] <= day <= s['end'][:10]]
                    top = C.Counter()
                    for sid, d, m, u, _ in self.events:
                        if d == day and self.sessions[sid]['tool'] == tool:
                            top[sid] += sum(u[k] for k in ('input_noncache', 'output', 'cache_write'))
                    anomalies.append({'tool': tool, 'date': day, 'headline_tokens': v,
                        'positive_day_median': median, 'ratio': round(v / median, 3),
                        'top_sessions': [{'id': sid, 'headline_tokens': n} for sid, n in top.most_common(5)],
                        'audit': 'global_response_dedup' if tool == 'claude' else 'raw_cumulative_deltas' if tool == 'codex' else 'unique_steps_or_turns'})
        supplemental = []
        for scope in ['all'] + sorted(tools):
            for metric in ('headline', 'cache_read'):
                vals = {}
                for day, ts in self.daily.items():
                    selected = list(ts.values()) if scope == 'all' else [ts[scope]] if scope in ts else []
                    if selected:
                        vals[day] = sum(sum(st['tokens'][k] for k in ('input_noncache', 'output', 'cache_write'))
                                        if metric == 'headline' else st['tokens']['cache_read'] for st in selected)
                positive = [v for v in vals.values() if v > 0]
                median = statistics.median(positive) if positive else 0
                for day, v in sorted(vals.items()):
                    if median and v > median * 30:
                        supplemental.append({'scope': scope, 'metric': metric, 'date': day,
                            'tokens': v, 'positive_day_median': median, 'ratio': round(v / median, 3)})
        return {'checks': sums, 'all_passed': all(sums.values()), 'daily_outliers_over_30x': anomalies,
            'all_scope_daily_outliers_over_30x': supplemental,
            'codex_last_cumulative_sum': {k: sum(s['last'][k] for s in self.codex_totals) for k in FIELDS},
            'codex_period_delta_sum': {k: sum(s['period_deltas'][k] for s in self.codex_totals) for k in FIELDS}}


def protobuf_fields(data):
    """Minimal protobuf wire reader; returns only direct fields, never prints data."""
    out = C.defaultdict(list)
    if not isinstance(data, bytes):
        return out
    def vint(i):
        v = shift = 0
        while i < len(data) and shift < 70:
            b = data[i]
            i += 1
            v |= (b & 127) << shift
            if b < 128:
                return v, i
            shift += 7
        raise ValueError()
    i = 0
    try:
        while i < len(data):
            tag, i = vint(i)
            field, wire = tag >> 3, tag & 7
            if not field:
                break
            if wire == 0:
                v, i = vint(i)
            elif wire in (1, 5):
                n = 8 if wire == 1 else 4
                v = data[i:i+n]
                i += n
            elif wire == 2:
                n, i = vint(i)
                if i+n > len(data):
                    break
                v = data[i:i+n]
                i += n
            else:
                break
            out[field].append(v)
    except ValueError:
        pass
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--home', required=True)
    ap.add_argument('--device', required=True)
    ap.add_argument('--out', required=True)
    exclusion_options(ap)
    ap.add_argument('--automated-prefix', action='append', default=[], metavar='TEXT',
                    help='treat prompts starting with TEXT as automated input, not typed by a person; repeatable')
    ap.add_argument('--topic-keywords', type=Path, metavar='FILE',
                    help='UTF-8 lines of "topic word word ..." added to the topic dictionaries; # starts a comment')
    ap.add_argument('--start', default=None, help='집계 시작일 YYYY-MM-DD (기본: 올해 1월 1일)')
    ap.add_argument('--end', default=None, help='집계 마지막 날 YYYY-MM-DD, 그날 포함 (기본: 오늘)')
    ap.add_argument('--utc-offset', type=int, default=9, help='시간대, UTC 기준 시간 차 (기본: 9)')
    args = ap.parse_args()
    global TZ, START, END
    TZ = D.timezone(D.timedelta(hours=args.utc_offset))
    today = D.datetime.now(TZ).date()
    s_day = D.date.fromisoformat(args.start) if args.start else D.date(today.year, 1, 1)
    e_day = D.date.fromisoformat(args.end) if args.end else today
    START = D.datetime(s_day.year, s_day.month, s_day.day, tzinfo=TZ)
    END = D.datetime(e_day.year, e_day.month, e_day.day, tzinfo=TZ) + D.timedelta(days=1)  # exclusive
    set_automated_prefixes(args.automated_prefix)
    if args.topic_keywords:
        try:
            add_topic_keywords(load_topic_keywords(args.topic_keywords))
        except (OSError, UnicodeError, ValueError) as e:
            ap.error(f'could not read topic keywords file: {e}')
    try:
        exclusions = load_exclusions(args.exclude_project, args.exclusions)
    except (OSError, UnicodeError):
        ap.error('could not read exclusions file as UTF-8')
    parser = Parser(args.home, args.device, exclusions)
    interrupted = False
    try:
        for action in (parser.parse_claude, lambda: parser.parse_history('claude'), parser.parse_codex,
                       lambda: parser.parse_history('codex'), parser.parse_agy, parser.parse_grok, parser.parse_goose):
            action()
    except TimeoutError:
        interrupted = True
    result = parser.finalize()
    result['incomplete'] = interrupted
    output = {args.device: result}
    if not excluded_names_absent(output, exclusions):
        ap.exit(1, 'validation failed: excluded_names_absent\n')
    out = Path(args.out).expanduser()
    # 결과는 어디에 써도 되지만, 읽기 전용인 로그 폴더 안에는 쓰지 않는다.
    home = Path(args.home).expanduser().resolve()
    for d in ('.claude', '.codex', '.gemini', '.grok', '.config/goose'):
        if out.resolve().is_relative_to(home / d):
            ap.error('refusing to write inside a log folder: ' + d)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Atomic write. Refuse symlink destinations to protect source folders.
    if out.is_symlink():
        raise ValueError('Output must not be a symbolic link')
    tmp = out.with_suffix(out.suffix + '.tmp')
    if tmp.is_symlink():
        raise ValueError('Temporary output must not be a symbolic link')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
        f.write('\n')
    tmp.replace(out)
    print(json.dumps({'complete': not interrupted, 'checks': result['validation']['checks'],
                      'excluded': result['excluded'],
                      'sessions': result['totals']['sessions'], 'elapsed_seconds': result['elapsed_seconds']}), flush=True)
    if interrupted:
        raise SystemExit(2)


if __name__ == '__main__':
    main()
