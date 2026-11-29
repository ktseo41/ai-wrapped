#!/usr/bin/env python3
"""Offline, standard-library aggregation of sanitized parse.py device outputs.

All output paths are confined to this script's work directory. Only bounded
sensitive_* fields and intent labels carry prompt excerpts. Prices are local.
"""
import argparse
import collections as C
import copy
import datetime as D
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re
import sys
from parse import (classification_checks, finish_classification, ratio,
                   exclusion_options, load_exclusions)
from extra_stats import merge_extra, parse_web_activity, extra_checks
from output_privacy import excluded_names_absent
from claude_backfill import usage_scenarios, adoption_records, claude_log_days, observation_precedes, backfill_checks
from coverage_compare import add_period_analysis, build_coverage_windows, comparison_checks

FIELDS = ('input_noncache', 'output', 'cache_write', 'cache_read', 'reasoning')
RATE = Decimal('1335.52')  # --usd-krw 로 바꾼다
RATE_DATE = '2026-11-29'  # --rate-date 로 바꾼다
ROOT = Path(__file__).resolve().parent


def zero():
    return dict.fromkeys(FIELDS, 0)


def add(a, b, scale=1):
    for k in FIELDS:
        a[k] += b.get(k, 0) * scale


def headline(t):
    return sum(t.get(k, 0) for k in FIELDS[:3])


def summed(items):
    out = zero()
    for t in items:
        add(out, t)
    return out


def percentages(values):
    """Largest remainder at .0001 percentage points; totals exactly 100%."""
    total = sum(values.values())
    if not total:
        return dict.fromkeys(values, 0.0)
    units = {k: int(Decimal(v) * 1000000 / Decimal(total)) for k, v in values.items()}
    order = sorted(values, key=lambda k: (-(Decimal(values[k]) * 1000000 / Decimal(total) - units[k]), k))
    for k in order[:1000000 - sum(units.values())]:
        units[k] += 1
    return {k: v / 10000 for k, v in units.items()}


def normalize(model):
    model = model.lower().rsplit('/', 1)[-1]
    old = None
    while old != model:
        old = model
        model = re.sub(r'-(?:20\d{2}-\d{2}-\d{2}|20\d{6})$', '', model)
        model = re.sub(r'-(?:tiered-(?:xhigh|high|medium|low)|xhigh|high|medium|low|fast|trial)$', '', model)
    return model


class Pricing:
    def __init__(self, prices):
        self.prices = prices
        self.index = C.defaultdict(list)
        for key, v in prices.items():
            if isinstance(v, dict) and all(isinstance(v.get(k), (int, float)) for k in
                    ('input_cost_per_token', 'output_cost_per_token')):
                self.index[normalize(key)].append(key)

    def choose(self, keys):
        def rank(k):
            native = ('gemini/', 'xai/', 'anthropic/', 'openai/')
            return (0 if '/' not in k else 1 if k.startswith(native) else 2, len(k), k)
        return min(keys, key=rank)

    def match(self, model):
        n = normalize(model)
        if n.startswith('unknown('):
            return {'model': model, 'normalized': n, 'status': 'unknown_excluded', 'estimated': False}
        estimated, reason = False, 'local price snapshot; exact or documented configuration/date/provider normalization'
        candidates = self.index.get(n)
        if not candidates:
            aliases = {'gemini-3.8-flash-n': 'gemini-3.8-flash',
                       'gpt-5.3-codex-spark': 'gpt-5.3-codex'}
            if n.endswith('-build') and n.startswith('grok-'):
                target = n[:-6]
                reason = 'Grok build alias; same numbered Grok API family used as proxy'
            else:
                target = aliases.get(n)
                reason = ('Spark has no numeric API price in snapshot; same-version Codex proxy'
                          if 'spark' in n else 'flash-n variant has no separate price in snapshot; same-version Flash proxy')
            if target and self.index.get(target):
                candidates, estimated = self.index[target], True
        if not candidates:
            # Only infer across numbered versions when the same named family exists.
            family = re.sub(r'\d+(?:\.\d+)?', '#', n)
            eligible = [x for x in self.index if re.sub(r'\d+(?:\.\d+)?', '#', x) == family]
            if eligible:
                nums = lambda s: [float(x) for x in re.findall(r'\d+(?:\.\d+)?', s)]
                target = min(eligible, key=lambda x: (sum(abs(a-b) for a,b in zip(nums(x), nums(n))), x))
                candidates, estimated = self.index[target], True
                reason = 'nearest numbered version in same named model family: ' + target
        if not candidates:
            return {'model': model, 'normalized': n, 'status': 'unmatched', 'estimated': False,
                    'reason': 'no defensible same-family price; alias names no priced model'}
        key = self.choose(candidates)
        p = self.prices[key]
        rates = {}
        for f, source in [('input_noncache', 'input_cost_per_token'), ('output', 'output_cost_per_token'),
                          ('cache_write', 'cache_creation_input_token_cost'), ('cache_read', 'cache_read_input_token_cost')]:
            rates[f] = p.get(source)
        return {'model': model, 'normalized': n, 'status': 'matched', 'price_key': key,
                'estimated': estimated, 'reason': reason, 'rates_usd_per_token': rates}

    @staticmethod
    def cost(tokens, match):
        if match['status'] != 'matched':
            return Decimal(0), Decimal(0)
        rates = match['rates_usd_per_token']
        cost = Decimal(0)
        for k in FIELDS[:4]:
            if tokens.get(k, 0):
                r = rates[k]
                if r is None:
                    # Explicit fallback, not a silent free cache rate.
                    r = rates['input_noncache']
                    match['estimated'] = True
                    match.setdefault('rate_fallbacks', {})[k] = 'missing cache price: ordinary input rate'
                cost += Decimal(tokens[k]) * Decimal(str(r))
        cache_rate = rates['cache_read'] if rates['cache_read'] is not None else rates['input_noncache']
        savings = Decimal(tokens.get('cache_read', 0)) * (Decimal(str(rates['input_noncache'])) - Decimal(str(cache_rate)))
        return cost, savings


def money(x):
    return {'usd': float(round(x, 8)), 'krw': float(round(x * RATE, 4))}


def inferred_dates(s, daily):
    if 'activity_dates' in s:
        return set(s['activity_dates'])
    start, end = (s.get('start') or '')[:10], (s.get('end') or '')[:10]
    candidates = [d for d in daily if start <= d <= end and s['tool'] in daily[d]]
    n = s.get('usage_days', 0)
    if len(candidates) == n:
        return set(candidates)
    if n == 1 and start:
        return {start}
    # Bounds known, internal dates unrecoverable from legacy aggregate files.
    return {d for d in (start, end) if d} | set(candidates[:max(0, n-2)])


def legacy_ledger(data, warnings):
    """Conserve both session and day/model marginals, estimating missing joins.

    Older JSON has no session x day x model table. This transportation allocation
    is explicitly approximate; it cannot reconstruct source events. Never use it
    to replace exact daily/model totals when there are no duplicated sessions.
    """
    sessions = data['sessions']
    result = {s['id']: copy.deepcopy(s.get('usage_by_day_model', {})) for s in sessions}
    missing = [s for s in sessions if 'usage_by_day_model' not in s]
    if not missing:
        return result
    warnings.append('legacy session/day/model joins allocated from conserved marginals; multi-model session costs and daily project ranks are estimates')
    slots = {(d, s, m): dict(z['tokens']) for d, ts in data['daily'].items()
             for s, st in ts.items() for m, z in st['models'].items()}
    for s in sessions:
        for d, ms in result[s['id']].items():
            for m, t in ms.items():
                add(slots[(d, s['tool'], m)], t, -1)
    for f in FIELDS:
        # A flow network preserves both margins without assigning use outside
        # the observed session time range or to an unobserved session model.
        columns = [k for k, t in slots.items() if t[f] > 0]
        rows = [s for s in missing if s['tokens'][f] > 0]
        if any(s['tokens'][f] < 0 for s in missing):
            raise ValueError('negative legacy session token marginal requires source-level audit')
        source, sink = 0, 1
        graph = [[] for _ in range(2 + len(rows) + len(columns))]
        def edge(u, v, cap):
            forward = [v, cap, len(graph[v])]
            graph[u].append(forward)
            graph[v].append([u, 0, len(graph[u])-1])
            return forward
        for ix, key in enumerate(columns):
            edge(2+len(rows)+ix, sink, slots[key][f])
        allocations = []
        expected = 0
        for ix, session in enumerate(rows):
            amount = session['tokens'][f]
            expected += amount
            node = 2+ix
            edge(source, node, amount)
            start, end = session['start'][:10], session['end'][:10]
            for jx, key in enumerate(columns):
                day, tool, model = key
                if tool == session['tool'] and model in session['models'] and start <= day <= end:
                    cap = min(amount, slots[key][f])
                    e = edge(node, 2+len(rows)+jx, cap)
                    allocations.append((session['id'], key, e, cap))
        delivered = 0
        while True:
            level = [-1]*len(graph)
            level[source] = 0
            queue = C.deque([source])
            while queue:
                u = queue.popleft()
                for v, cap, _ in graph[u]:
                    if cap and level[v] < 0:
                        level[v] = level[u]+1
                        queue.append(v)
            if level[sink] < 0:
                break
            cursor = [0]*len(graph)
            def push(u, amount):
                if u == sink:
                    return amount
                while cursor[u] < len(graph[u]):
                    e = graph[u][cursor[u]]
                    v, cap, rev = e
                    if cap and level[v] == level[u]+1:
                        sent = push(v, min(cap, amount))
                        if sent:
                            e[1] -= sent
                            graph[v][rev][1] += sent
                            return sent
                    cursor[u] += 1
                return 0
            while True:
                sent = push(source, expected-delivered)
                if not sent:
                    break
                delivered += sent
        if delivered != expected:
            raise ValueError('legacy day/model/session marginals cannot be reconciled within observed dates and models')
        for sid, (day, tool, model), e, cap in allocations:
            take = cap-e[1]
            if take:
                result[sid].setdefault(day, {}).setdefault(model, zero())[f] += take
                slots[(day, tool, model)][f] -= take
    if any(any(t.values()) for t in slots.values()):
        raise ValueError('unallocated daily token marginal')
    return result


def group_sessions(sessions, field, dates):
    out = {}
    for s in sessions:
        key = s[field]
        z = out.setdefault(key, {'tokens': zero(), 'sessions': 0, 'prompts': 0,
                                 'responses': 0, '_days': set()})
        add(z['tokens'], s['tokens'])
        z['sessions'] += 1
        z['prompts'] += s['prompt_count']
        z['responses'] += s['response_count']
        z['_days'].update(dates[s['id']])
    for z in out.values():
        z['activity_dates'] = sorted(z.pop('_days'))
        z['usage_days'] = len(z['activity_dates'])
        z['headline_tokens'] = headline(z['tokens'])
    return out


def streaks(days, as_of):
    days = sorted(set(days))
    best, run, best_end = 0, 0, None
    previous = None
    for d in days:
        date = D.date.fromisoformat(d)
        run = run + 1 if previous and (date-previous).days == 1 else 1
        if run > best:
            best, best_end = run, d
        previous = date
    current = 0
    date = D.date.fromisoformat(as_of)
    dayset = set(days)
    # Strictly anchored on as_of. Yesterday-only activity does not count today.
    while date.isoformat() in dayset:
        current += 1
        date -= D.timedelta(days=1)
    return {'longest_days': best, 'longest_end': best_end, 'current_days': current,
            'as_of': as_of, 'current_requires_activity_on_as_of': True}


def rank(groups, metric, n=10):
    return [{'name': k, **v} for k, v in sorted(groups.items(), key=lambda kv:
            (-kv[1][metric], kv[0]))[:n]]


def merge_classification(devices):
    """Add sanitized observations only from devices carrying the new schema.

    These aggregate-only observations cannot use the usage-session dedup ledger,
    especially for history-only inputs. Make that coverage limitation explicit.
    """
    results = {}
    for key in ('topics', 'emotions'):
        available = {d: data[key] for d, data in devices.items() if key in data}
        if not available:
            results[key] = None
            continue
        if any(v.get('schema_version') != 1 for v in available.values()):
            raise ValueError('unsupported classification schema: ' + key)
        out = copy.deepcopy(next(iter(available.values())))

        def counts(target, source):
            for k, v in source.items():
                target[k] = target.get(k, 0) + v

        for data in list(available.values())[1:]:
            out['prompt_count'] += data['prompt_count']
            for dim in ('monthly', 'by_tool') + (('hourly',) if key == 'emotions' else ()):
                counts(out[dim], data[dim])
            if key == 'topics':
                out['session_count'] += data['session_count']
                out['context_prompt_count'] += data['context_prompt_count']
                for k, z in data['categories'].items():
                    dest = out['categories'][k]
                    for metric in ('prompt_count', 'primary_prompt_count', 'session_count'):
                        dest[metric] += z[metric]
                    for dim in ('by_tool', 'by_project'):
                        counts(dest[dim], z[dim])
                    for month, m in z['monthly'].items():
                        target = dest['monthly'].setdefault(month, {'prompt_count': 0, 'primary_prompt_count': 0})
                        for metric in ('prompt_count', 'primary_prompt_count'):
                            target[metric] += m[metric]
            else:
                for k, z in data['signals'].items():
                    dest = out['signals'][k]
                    dest['prompt_count'] += z['prompt_count']
                    for dim in ('monthly', 'hourly', 'by_tool', 'daily'):
                        counts(dest[dim], z[dim])
        if key == 'topics':
            out['quality_by_device'] = {d: copy.deepcopy(v['quality']) for d, v in available.items()}
            # Each device draws its own sample; avoid calling the union one
            # uniform 200-prompt sample or retaining the first device's quality.
            out.pop('quality', None)
            out['context_prompt_ratio'] = ratio(out['context_prompt_count'], out['prompt_count'])
        out['coverage_devices'] = list(available)
        out['missing_devices'] = [d for d in devices if d not in available]
        out['coverage_label'] = next(iter(available)) + ' 만' if len(available) == 1 else ' + '.join(available)
        out['cross_device_prompt_dedup_available'] = False
        results[key] = out
    finish_classification(results['topics'], results['emotions'])
    return results


def retained_excluded_projects(value, exclusions):
    """Inspect project-bearing fields, including history-only/auxiliary data."""
    found = set()
    if isinstance(value, dict):
        for key, child in value.items():
            if key in ('projects', 'by_project') and isinstance(child, dict):
                found.update(exclusions.intersection(child))
            elif key in ('project', 'representative_project') and isinstance(child, str):
                if child in exclusions:
                    found.add(child)
            elif key in ('top_projects_3', 'longest_projects_5', 'one_day_project_list') and isinstance(child, list):
                for row in child:
                    label = row.get('name') if isinstance(row, dict) else row
                    if isinstance(label, str) and label in exclusions:
                        found.add(label)
            found.update(retained_excluded_projects(child, exclusions))
    elif isinstance(value, list):
        for child in value:
            found.update(retained_excluded_projects(child, exclusions))
    return found


def merge(devices, prices, as_of=None, web_activity_path=None, exclude_projects=(),
          delegated_correction=False):
    if as_of is None:
        import datetime
        as_of = datetime.date.today().isoformat()
    warnings = []
    exclusions = set(exclude_projects)
    retained = retained_excluded_projects(devices, exclusions) if exclusions else set()
    if retained:
        warnings.append(f'exclusion validation failed: {len(retained)} excluded project(s) remain in inputs; reparse sources; no totals subtracted')
    periods = {json.dumps(d['period'], sort_keys=True) for d in devices.values()}
    if len(periods) != 1:
        raise ValueError('input periods differ')
    for device, d in devices.items():
        if d.get('incomplete') or not d['validation']['all_passed']:
            raise ValueError('incomplete or invalid device: ' + device)
        if summed(s['tokens'] for s in d['sessions']) != d['totals']['tokens']:
            raise ValueError('session totals inconsistent: ' + device)
    owners, duplicates = {}, []
    for device, data in devices.items():
        for s in data['sessions']:
            key = s.get('canonical_session_id', s['id'])
            # Also match legacy hashes when a canonical id was newly introduced.
            old = owners.get(key) or next((v for v in owners.values() if v[1]['id'] == s['id']), None)
            if old:
                previous_device, previous = old
                score = lambda x: (headline(x['tokens']) + x['tokens']['cache_read'],
                                   x['message_count'], x.get('end') or '')
                winner = (device, s) if score(s) > score(previous) else old
                duplicates.append({'session': s['id'], 'devices': [previous_device, device],
                                   'selected_device': winner[0], 'policy': 'whole most complete snapshot; never sum copies'})
                # remove alias before storing winner
                owners = {k: v for k, v in owners.items() if v is not old}
                owners[key] = winner
            else:
                owners[key] = (device, s)
    chosen = {(d, s['id']) for d, s in owners.values()}
    ledgers = {device: legacy_ledger(data, warnings) for device, data in devices.items()}
    sessions, dates, daily, device_totals = [], {}, {}, {}
    for device, data in devices.items():
        kept = [s for s in data['sessions'] if (device, s['id']) in chosen]
        device_totals[device] = {'tokens': summed(s['tokens'] for s in kept), 'sessions': len(kept),
                                'source_sessions': len(data['sessions']),
                                'excluded_duplicate_sessions': len(data['sessions']) - len(kept)}
        excluded_tokens = dict(data['totals']['tokens'])
        add(excluded_tokens, device_totals[device]['tokens'], -1)
        device_totals[device]['excluded_duplicate_tokens'] = excluded_tokens
        adjusted = copy.deepcopy(data['daily'])
        for s in data['sessions']:
            if (device, s['id']) in chosen:
                continue
            for day, ms in ledgers[device][s['id']].items():
                for m, t in ms.items():
                    add(adjusted[day][s['tool']]['tokens'], t, -1)
                    add(adjusted[day][s['tool']]['models'][m]['tokens'], t, -1)
        activity = {(day, s['tool']) for s in kept for day in (inferred_dates(s, data['daily']) | set(ledgers[device][s['id']]))}
        device_totals[device]['usage_days'] = len({d for d, tool in activity})
        for day, ts in adjusted.items():
            for tool, st in ts.items():
                if len(kept) != len(data['sessions']) and (day, tool) not in activity:
                    continue
                z = daily.setdefault(day, {}).setdefault(tool, {'tokens': zero(), 'models': {}})
                add(z['tokens'], st['tokens'])
                for m, md in st['models'].items():
                    add(z['models'].setdefault(m, {'tokens': zero()})['tokens'], md['tokens'])
        for s in kept:
            z = copy.deepcopy(s)
            z['device'] = device
            z['usage_by_day_model'] = ledgers[device][s['id']]
            z['usage_allocation_estimated'] = 'usage_by_day_model' not in s and (len(s['models']) > 1 or s['usage_days'] > 1)
            sessions.append(z)
            dates[s['id']] = inferred_dates(s, data['daily'])
    total = summed(s['tokens'] for s in sessions)
    tools = group_sessions(sessions, 'tool', dates)
    projects = group_sessions(sessions, 'project', dates)
    models, monthly_models, daily_projects = {}, {}, {}
    for day, ts in daily.items():
        for tool, st in ts.items():
            for m, md in st['models'].items():
                z = models.setdefault(m, {'tokens': zero(), 'first_date': day, 'last_date': day})
                add(z['tokens'], md['tokens'])
                z['first_date'], z['last_date'] = min(z['first_date'], day), max(z['last_date'], day)
                mm = monthly_models.setdefault(day[:7], {}).setdefault(m, {'headline_tokens': 0})
                mm['headline_tokens'] += headline(md['tokens'])
    for project_name, z in projects.items():
        source_counts = [data['projects'][project_name]['usage_days'] for data in devices.values()
                         if project_name in data['projects']]
        related = [ss for ss in sessions if ss['project'] == project_name]
        uncertain = any('activity_dates' not in ss and ss['usage_days'] > 1 and
            len([day for day in devices[ss['device']]['daily']
                 if ss['start'][:10] <= day <= ss['end'][:10] and ss['tool'] in devices[ss['device']]['daily'][day]]) != ss['usage_days']
            for ss in related)
        z['activity_dates_estimated'] = uncertain
        z['usage_days_estimated'] = uncertain
        z['usage_days_bounds'] = [max(source_counts, default=0), min(len(daily), sum(source_counts))]
        if not uncertain:
            z['usage_days_bounds'] = [z['usage_days'], z['usage_days']]
    for m, z in models.items():
        z['headline_tokens'] = headline(z['tokens'])
    for tool, z in tools.items():
        # Tool use days are exactly observed at day/tool level in old files too.
        z['activity_dates'] = sorted(d for d, ts in daily.items() if tool in ts)
        z['usage_days'] = len(z['activity_dates'])
    for s in sessions:
        for day, ms in s['usage_by_day_model'].items():
            daily_projects.setdefault(day, C.Counter())[s['project']] += sum(headline(t) for t in ms.values())

    pricing = Pricing(prices)
    matches = {m: pricing.match(m) for m in models}
    model_costs, monthly_costs, day_costs, session_costs = {}, C.defaultdict(Decimal), C.defaultdict(Decimal), {}
    full_cost, estimated_cost, savings = Decimal(0), Decimal(0), Decimal(0)
    for m, z in models.items():
        cost, saved = pricing.cost(z['tokens'], matches[m])
        model_costs[m] = {**matches[m], 'tokens': z['tokens'], 'cost': money(cost), 'cache_savings': money(saved)}
        full_cost += cost
        savings += saved
        if matches[m]['estimated']:
            estimated_cost += cost
    for day, ts in daily.items():
        for st in ts.values():
            for m, md in st['models'].items():
                cost, _ = pricing.cost(md['tokens'], matches[m])
                day_costs[day] += cost
                monthly_costs[day[:7]] += cost
    for s in sessions:
        cost = sum((pricing.cost(t, matches[m])[0] for ms in s['usage_by_day_model'].values()
                    for m, t in ms.items()), Decimal(0))
        session_costs[s['id']] = cost
        s['api_cost'] = money(cost)
    for device, z in device_totals.items():
        z['api_cost'] = money(sum((session_costs[s['id']] for s in sessions
                                   if s['device'] == device), Decimal(0)))

    # Aggregate auxiliary counts. Legacy files lack session attribution for these.
    calls = {k: C.Counter() for k in ('names', 'command_first_words', 'mcp_servers', 'skills', 'agent_types')}
    matrix = [[0]*24 for _ in range(7)]
    habit_count, char_sum, max_chars = 0, 0, 0
    habit_fields = C.Counter()
    thanks, frustration, words = C.Counter(), C.Counter(), C.Counter()
    compact, interrupt, subresponses, allresponses = 0, 0, 0, 0
    history_daily = C.Counter()
    for device, data in devices.items():
        for st in data['tool_calls'].values():
            for k in calls:
                calls[k].update(st.get(k, {}))
        h = data['habits']['combined']
        habit_count += h['prompt_count']
        char_sum += h['mean_chars'] * h['prompt_count']
        max_chars = max(max_chars, h['max_chars'])
        for k in ('korean_prompt_count', 'non_korean_prompt_count'):
            habit_fields[k] += h[k]
        thanks.update(h['thanks_monthly']); frustration.update(h['frustration_monthly'])
        for w in data['sensitive_words']:
            words[w['word']] += w['count']
        for wd in range(7):
            for hour in range(24):
                matrix[wd][hour] += h['weekday_hour'][wd][hour]
        cd, dg = data.get('claude_details', {}), data.get('diagnostics', {})
        compact += cd.get('compact_boundaries', 0) + dg.get('codex_compactions', 0)
        interrupt += cd.get('interrupts', 0) + dg.get('codex_interrupts', 0)
        subresponses += cd.get('sidechain_responses', 0)
        history_daily.update(data.get('history_inputs', {}).get('claude', {}).get('daily', {}))
    subresponses += sum(s['response_count'] for s in sessions if s['kind'] == 'subagent')
    allresponses = sum(s['response_count'] for s in sessions)
    if duplicates:
        warnings.append('tool/habit/history/compact counters lack legacy session attribution; source sums may include duplicate-session observations')
    claude_days = set(tools.get('claude', {}).get('activity_dates', []))
    hist_only = {d: n for d, n in history_daily.items() if d not in claude_days}
    all_days = set(daily)
    heatmap = {d: sum(headline(st['tokens']) for st in ts.values()) for d, ts in sorted(daily.items())}
    busiest_day = max(heatmap, key=lambda d: (heatmap[d], d), default=None)
    expensive_day = max(day_costs, key=day_costs.get, default=None)
    expensive_session = max(sessions, key=lambda s: session_costs[s['id']], default=None)
    longest = max(sessions, key=lambda s: s['active_seconds'], default=None)
    night_sessions = sum(2 <= D.datetime.fromisoformat(s['start']).hour < 5 for s in sessions if s['start'])
    prompt_hours = [sum(row[h] for row in matrix) for h in range(24)]
    prompt_weekdays = [sum(row) for row in matrix]
    prompt_n = sum(prompt_hours)
    one_night = sum(z['usage_days'] == 1 for z in projects.values())
    session_starts = [D.datetime.fromisoformat(s['start']) for s in sessions if s['start']]
    tool_shares = {metric: percentages({k: (z['headline_tokens'] if metric == 'tokens' else z[metric])
                   for k, z in tools.items()}) for metric in ('tokens', 'sessions', 'usage_days')}
    device_shares = percentages({k: headline(z['tokens']) for k, z in device_totals.items()})
    agent_kinds = sorted({s['kind'] for s in sessions if s['kind'] not in ('unknown', 'interactive')})
    cards = {
        'tokens': {'headline': headline(total), 'cache_read_separate': total['cache_read'], 'components': total,
                   'headline_definition': 'input_noncache + output + cache_write; reasoning already in output'},
        'tool_shares': {**tool_shares, 'usage_days_denominator': 'sum of tool-active-days; same calendar day can belong to several tools'},
        'top_models_10': rank(models, 'headline_tokens'),
        'monthly_primary_models': {month: rank(ms, 'headline_tokens', 1)[0] for month, ms in sorted(monthly_models.items())},
        'device_shares': {'tokens': device_shares, 'sessions': percentages({k:z['sessions'] for k,z in device_totals.items()}),
                          'usage_days': percentages({k:z['usage_days'] for k,z in device_totals.items()}),
                          'usage_days_denominator': 'sum of device-active-days'},
        'top_projects_5': {k: rank(projects, k, 5) for k in ('headline_tokens', 'sessions', 'usage_days')},
        'one_day_projects': one_night,
        'daily_heatmap': heatmap,
        'time_distribution': {'basis': 'human prompts, including unmatched Claude history habits', 'weekday_hour': matrix,
                              'hour': prompt_hours, 'weekday_monday_zero': prompt_weekdays},
        'streaks': streaks(all_days, as_of),
        'streaks_with_claude_history': streaks(all_days | set(hist_only), as_of),
        'busiest_day': {'date': busiest_day, 'headline_tokens': heatmap.get(busiest_day, 0),
                        'top_projects_3': [{'name': p, 'headline_tokens': v} for p,v in daily_projects.get(busiest_day, C.Counter()).most_common(3)],
                        'legacy_project_allocation_estimated': any(s['usage_allocation_estimated'] and busiest_day in s['usage_by_day_model'] for s in sessions)},
        'longest_session': {k: longest[k] for k in ('id', 'tool', 'device', 'project', 'active_seconds')} if longest else None,
        'sessions_starting_02_to_05': night_sessions,
        'weekend_ratio': {'prompt_percent': 100*sum(prompt_weekdays[5:])/prompt_n if prompt_n else 0,
                          'session_start_percent': 100*sum(t.weekday()>=5 for t in session_starts)/len(session_starts) if session_starts else 0},
        'top_tool_calls': calls['names'].most_common(20), 'top_bash_commands_5': calls['command_first_words'].most_common(5),
        'top_mcp_servers': calls['mcp_servers'].most_common(20), 'top_skills': calls['skills'].most_common(20),
        'compactions': compact, 'interrupts': interrupt,
        'habits': {'prompt_count': habit_count, 'mean_chars': char_sum/habit_count if habit_count else 0,
                   'max_chars': max_chars, **habit_fields, 'thanks_count': sum(thanks.values()),
                   'frustration_count': sum(frustration.values()), 'thanks_monthly': dict(thanks),
                   'frustration_monthly': dict(frustration), 'safe_words_top': words.most_common(30)},
        'model_first_use': {m: z['first_date'] for m,z in models.items()},
        'claude_history_supplement': {'history_prompt_observations': sum(history_daily.values()),
             'history_only_days': sorted(hist_only), 'history_only_day_count': len(hist_only),
             'history_only_prompt_count': sum(hist_only.values()), 'daily': hist_only,
             'conversation_prompts_plus_history_only': tools.get('claude', {}).get('prompts', 0)+sum(hist_only.values()),
             'tokens_added': 0, 'cross_device_history_dedup_available': False},
        'persona_metrics': {'late_night_prompt_percent_02_to_05': 100*sum(prompt_hours[2:5])/prompt_n if prompt_n else 0,
             'subagent_response_percent': 100*subresponses/allresponses if allresponses else 0,
             'agent_kind_count': len(calls['agent_types']) if calls['agent_types'] else None,
             'agent_types': dict(calls['agent_types']), 'agent_types_coverage_devices': [d for d,x in devices.items() if any('agent_types' in z for z in x['tool_calls'].values())],
             'execution_kind_count': len(agent_kinds), 'execution_kinds': agent_kinds,
             'agent_kind_basis': 'distinct explicit subagent_type/agent_type in calls; legacy devices lack role metadata',
             'one_day_project_percent': 100*one_night/len(projects) if projects else 0,
             'cache_read_ratio_denominator': 'headline + cache_read; reasoning not added',
             'cache_read_percent': 100*total['cache_read']/(headline(total)+total['cache_read']) if headline(total)+total['cache_read'] else 0}}
    period = next(iter(devices.values()))['period']
    month = D.date.fromisoformat(period['start'][:10]).replace(day=1)
    last_day = D.date.fromisoformat(period['end_exclusive'][:10]) - D.timedelta(days=1)
    while month <= last_day:
        monthly_costs.setdefault(month.strftime('%Y-%m'), Decimal(0))
        month = D.date(month.year + (month.month == 12), month.month % 12 + 1, 1)
    costs = {'basis': 'API equivalent at local snapshot rates; not subscription charges',
             'usd_krw': float(RATE), 'exchange_rate_date': RATE_DATE,
             'total': money(full_cost), 'estimated': money(estimated_cost),
             'estimated_percent': float(100*estimated_cost/full_cost) if full_cost else 0,
             'models': model_costs, 'monthly': {m: money(v) for m,v in sorted(monthly_costs.items())},
             'daily': {d: money(v) for d,v in sorted(day_costs.items())},
             'most_expensive_day': {'date': expensive_day, 'cost': money(day_costs[expensive_day])} if expensive_day else None,
             'most_expensive_session': {**{k: expensive_session[k] for k in ('id','tool','project','device')},
                 'cost': money(session_costs[expensive_session['id']]),
                 'estimated_allocation': len(expensive_session['models']) > 1 and expensive_session['usage_allocation_estimated']} if expensive_session else None,
             'cache_read_savings': money(savings),
             'multi_model_session_allocation_count': sum(s['usage_allocation_estimated'] and len(s['models']) > 1 for s in sessions),
             'unmatched_models': [v for v in model_costs.values() if v['status']=='unmatched'],
             'unknown_excluded': [v for v in model_costs.values() if v['status']=='unknown_excluded']}
    checks = {'excluded_projects_absent': not retained,
              'device_tokens_equal_total': summed(z['tokens'] for z in device_totals.values()) == total,
              'tool_tokens_equal_total': summed(z['tokens'] for z in tools.values()) == total,
              'model_tokens_equal_total': summed(z['tokens'] for z in models.values()) == total,
              'project_tokens_equal_total': summed(z['tokens'] for z in projects.values()) == total,
              'daily_tokens_equal_total': summed(st['tokens'] for ts in daily.values() for st in ts.values()) == total,
              'session_tokens_equal_total': summed(s['tokens'] for s in sessions) == total,
              'device_sessions_equal_total': sum(z['sessions'] for z in device_totals.values()) == len(sessions),
              'tool_sessions_equal_total': sum(z['sessions'] for z in tools.values()) == len(sessions),
              'unique_session_ids': len({s.get('canonical_session_id', s['id']) for s in sessions}) == len(sessions),
              'monthly_cost_equal_total': sum(monthly_costs.values()) == full_cost,
              'daily_cost_equal_total': sum(day_costs.values()) == full_cost,
              'session_cost_equal_total': sum(session_costs.values()) == full_cost}
    for metric in ('tokens','sessions','usage_days'):
        values = tool_shares[metric]
        checks['tool_share_'+metric+'_100'] = not sum(values.values()) or abs(sum(values.values())-100)<1e-9
    checks['device_share_usage_days_100'] = not sum(cards['device_shares']['usage_days'].values()) or abs(sum(cards['device_shares']['usage_days'].values())-100)<1e-9
    checks['device_share_sessions_100'] = not sum(cards['device_shares']['sessions'].values()) or abs(sum(cards['device_shares']['sessions'].values())-100)<1e-9
    checks['device_share_tokens_100'] = not sum(device_shares.values()) or abs(sum(device_shares.values())-100)<1e-9
    checks['nonnegative_tokens'] = all(v>=0 for s in sessions for v in s['tokens'].values())
    warnings.extend(['legacy activity date joins can be inferred only; project day counts/one-day ratios are approximate for ambiguous multi-day sessions',
                     'command lists truncated to source top 20; global command ranks may omit candidates',
                     'words already truncated and allowlisted in each source; combined list is not unrestricted vocabulary',
                     'history entries have no per-event IDs in device JSON; cross-device observations cannot be deduplicated',
                     'WSL/Windows Codex legacy counters retained; empty anomaly arrays do not establish last-usage equivalence',
                     'projects identified by final folder name; same names may conflate distinct paths',
                     'active_seconds sums inter-event gaps <=30 minutes; it is not continuous wall-clock time'])
    counter_audits = {}
    for device, data in devices.items():
        codex_sessions = [ss for ss in data['sessions'] if ss['tool'] == 'codex']
        counter_audits[device] = {
            'counter_anomalies_count': len(data.get('counter_anomalies', [])),
            'legacy_decrease_records': data.get('diagnostics', {}).get('codex_cumulative_reset_records', 0),
            'decreases_ignored_as_resets': data.get('diagnostics', {}).get('codex_decreases_ignored_as_resets', 0),
            'near_zero_resets': data.get('diagnostics', {}).get('codex_near_zero_resets', 0),
            'session_totals_different_from_last_cumulative': sum(ss['tokens'] != ss.get('reported_last_cumulative_tokens', ss['tokens']) for ss in codex_sessions),
            'codex_sessions': len(codex_sessions),
            'daily_outliers_over_30x': data['validation'].get('all_scope_daily_outliers_over_30x', []),
            'last_usage_comparison_available': 'codex_usage_comparison' in data}
    classifications = merge_classification(devices)
    if classifications['topics'] is not None and classifications['emotions'] is not None:
        if classifications['topics']['coverage_devices'] == classifications['emotions']['coverage_devices']:
            checks.update(classification_checks(classifications['topics'], classifications['emotions']))
    cards.update(classifications)
    extra = merge_extra(devices, sessions, projects)
    checks.update(extra_checks(extra))
    cards.update(extra)
    web_activity = (parse_web_activity(Path(web_activity_path), as_of)
                    if web_activity_path and Path(web_activity_path).exists() else None)
    if web_activity:
        checks['web_monthly_visits_conserved'] = sum(web_activity['monthly_visits'].values()) == web_activity['total_visits']
    result = {'schema_version': 1, 'period': next(iter(devices.values()))['period'], 'devices': devices,
            'excluded': {'sessions': sum(d.get('excluded', {}).get('sessions', 0) for d in devices.values())},
            'device_totals': device_totals, 'totals': {'tokens': total, 'headline_tokens': headline(total),
            'sessions': len(sessions), 'responses': allresponses, 'prompts': sum(s['prompt_count'] for s in sessions),
            'usage_days': len(all_days)}, 'tools': tools, 'models': models, 'projects': projects,
            'daily': daily, 'sessions': sessions, 'cards': cards, 'costs': costs,
            'deduplication': {'duplicate_observations': duplicates, 'count': len(duplicates)},
            'counter_audits': counter_audits,
            **classifications,
            'extra': extra,
            **{k: extra[k] for k in ('anger', 'monthly_prompt_lengths', 'first_last_prompts',
                'sensitive_first_last', 'sensitive_top_phrases', 'sensitive_top_phrase_groups',
                'first_slash_command', 'top_slash_commands',
                'longest_projects_5', 'one_day_projects_by_month', 'intent_groups', 'subagent_roster', 'longest_sessions_3')},
            'web_activity': web_activity,
            'uncertainties': sorted(set(warnings)), 'validation': {'checks': checks, 'all_passed': all(checks.values())}}
    # A monitor observation is day-wide: filter again against ALL merged Claude
    # logs, then deduplicate monitor copies across devices before any day metric.
    supplemental, monitor_first = {}, {}
    merged_claude_days = claude_log_days(daily)
    for device, data in devices.items():
        block = data.get('claude_backfill', {})
        for day, row in block.get('daily', {}).items():
            if day in merged_claude_days:
                continue
            priority = {'claude_stats_cache': 3, 'monitor_cache': 2, 'monitor_hydrated': 1}
            if day not in supplemental or priority.get(row['source'], 0) > priority.get(supplemental[day]['source'], 0):
                supplemental[day] = copy.deepcopy(row)
        for model, row in block.get('model_first_observed', {}).items():
            if model not in monitor_first or observation_precedes(row, monitor_first[model]):
                monitor_first[model] = row
    result['claude_backfill'] = {'daily': dict(sorted(supplemental.items())),
        'day_count': len(supplemental), 'project_exclusions_applicable': False,
        'known_headline_tokens_added': sum(r['headline_tokens'] or 0 for r in supplemental.values()),
        'unconverted_raw_tokens_added': sum(r['raw_total_tokens'] for r in supplemental.values() if r['headline_tokens'] is None),
        'unconverted_raw_total_semantics': 'Legacy raw numeral sum across heterogeneous source units; use raw_tokens_by_source instead.',
        'raw_tokens_by_source': {s: sum(r['raw_total_tokens'] for r in supplemental.values() if r['source'] == s)
                                for s in sorted({r['source'] for r in supplemental.values()})},
        'ratio_converted_headline_tokens_separate': sum(r.get('ratio_converted_headline_tokens') or 0 for r in supplemental.values()),
        'monthly_model_usage_by_device': {d: data['claude_backfill'].get('monthly_model_usage', {})
            for d, data in devices.items() if 'claude_backfill' in data},
        'accounting': 'supplement kept separate from log totals; month evidence by device is not additive',
        'limitation': 'No project attribution; excluded activity can remain. Hydrated totals have unverified cache semantics.'}
    result['usage_scenarios'] = usage_scenarios(daily, supplemental, history_daily, as_of)
    result['model_adoption'] = adoption_records(cards['model_first_use'], monitor_first)
    stats_dates = sorted(d for d, r in supplemental.items() if r['source'] == 'claude_stats_cache')
    result['claude_stats_cache_used'] = bool(stats_dates)
    result['claude_stats_cache_supplemented_range'] = {
        'start': stats_dates[0], 'end_inclusive': stats_dates[-1]} if stats_dates else None
    result['claude_backfill'].update({'claude_stats_cache_used': bool(stats_dates),
        'stats_cache_supplemented_dates': stats_dates,
        'stats_cache_supplemented_range': result['claude_stats_cache_supplemented_range']})
    human = C.defaultdict(C.Counter)
    for data in devices.values():
        for day, counts in data.get('human_prompts_daily', {}).items():
            human[day].update(counts)
    result['human_prompts_daily'] = dict(sorted(human.items()))
    delegated = C.Counter({k: 0 for k in ('claude', 'codex', 'agy', 'grok', 'goose')})
    reasons = C.defaultdict(C.Counter)
    for data in devices.values():
        delegated.update(data.get('delegated_inputs_excluded', {}))
        for tool, counts in data.get('delegated_input_reasons', {}).items():
            reasons[tool].update(counts)
    result['delegated_inputs_excluded'] = dict(delegated)
    result['delegated_input_reasons'] = dict(reasons)
    result['human_input_selection_version'] = 3
    result['delegated_input_coverage_devices'] = [d for d, v in devices.items()
        if v.get('human_input_selection_version') == 3]
    result['delegated_input_missing_devices'] = [d for d, v in devices.items()
        if v.get('human_input_selection_version') != 3]
    result['delegated_input_counts_basis'] = 'sum of source observations; cross-device prompt dedup unavailable'
    if result['delegated_input_missing_devices']:
        result['uncertainties'].append('delegated input filtering missing on some devices; reparse sources before using merged human prompt rankings')

    add_period_analysis(result, 'merged')
    result['coverage_windows'] = {}
    for device, data in devices.items():
        result['coverage_windows'].update(build_coverage_windows(data, device))
    result['prompts_by_tool_month'].update({
        'coverage_devices': [d for d, v in devices.items() if 'human_prompts_daily' in v],
        'missing_devices': [d for d, v in devices.items() if 'human_prompts_daily' not in v],
        'cross_device_prompt_dedup_available': False})
    checks.update(comparison_checks(result))
    for key in ('coverage_windows', 'fair_compare', 'prompts_by_tool_month', 'claude_estimate'):
        cards[key] = result[key]
    cards['usage_scenarios'] = result['usage_scenarios']
    cards['model_adoption'] = result['model_adoption']
    checks.update(backfill_checks(result['claude_backfill'], daily))
    checks['excluded_names_absent'] = excluded_names_absent(result, exclusions)
    result['validation']['all_passed'] = all(checks.values())
    if delegated_correction:
        from delegated_correction import apply_correction
        apply_correction(result, devices)
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('inputs', nargs='+', type=Path)
    ap.add_argument('--prices', type=Path, default=ROOT/'prices.json')
    ap.add_argument('--out', type=Path, default=ROOT/'stats.json')
    ap.add_argument('--as-of', default=None, help='기준일 YYYY-MM-DD (기본: 오늘)')
    ap.add_argument('--usd-krw', default=None, help='원/달러 환율 (기본: 코드에 적힌 값)')
    ap.add_argument('--rate-date', default=None, help='환율 기준일')
    ap.add_argument('--delegated-correction', action='store_true',
                    help='correct provable human-metric projections of legacy singleton model/day cohorts')
    ap.add_argument('--web-activity', type=Path, default=None,
                    help='Markdown file with the browser history tables (prompt.md 4.2); optional')
    exclusion_options(ap)
    args = ap.parse_args()
    global RATE, RATE_DATE
    if args.usd_krw:
        RATE = Decimal(args.usd_krw)
    if args.rate_date:
        RATE_DATE = args.rate_date
    if not args.as_of:
        import datetime
        args.as_of = datetime.date.today().isoformat()
    try:
        exclusions = load_exclusions(args.exclude_project, args.exclusions)
    except (OSError, UnicodeError):
        ap.error('could not read exclusions file as UTF-8')
    out = args.out.resolve()
    if not out.is_relative_to(ROOT) or args.out.is_symlink():
        ap.error('writes are confined to work/; use work/stats.json instead of ../stats.json')
    devices = {}
    for path in args.inputs:
        for device, data in json.loads(path.read_text()).items():
            if device in devices:
                ap.error('duplicate device input: '+device)
            devices[device] = data
    retained = retained_excluded_projects(devices, exclusions) if exclusions else set()
    if retained:
        print(f'warning: {len(retained)} excluded project(s) remain in inputs; reparse sources; no totals subtracted', file=sys.stderr)
        ap.exit(1, 'validation failed: excluded_projects_absent\n')
    if not excluded_names_absent(devices, exclusions):
        ap.exit(1, 'validation failed: excluded_names_absent\n')
    result = merge(devices, json.loads(args.prices.read_text()), args.as_of, args.web_activity,
                   exclude_projects=exclusions, delegated_correction=args.delegated_correction)
    result['price_snapshot'] = {'file': args.prices.name, 'sha256': hashlib.sha256(args.prices.read_bytes()).hexdigest()}
    result['validation']['checks']['excluded_names_absent'] = excluded_names_absent(result, exclusions)
    result['validation']['all_passed'] = all(result['validation']['checks'].values())
    if not result['validation']['all_passed']:
        raise ValueError(result['validation'])
    temp = out.with_suffix(out.suffix+'.tmp')
    if temp.is_symlink():
        raise ValueError('temporary output must not be a symlink')
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    temp.replace(out)
    print(json.dumps({'output': out.name, 'sessions': result['totals']['sessions'],
                      'cost': result['costs']['total'], 'validation': result['validation']}, ensure_ascii=False))


if __name__ == '__main__':
    main()
