"""Offline monitor supplement, kept separate from project-attributed log totals."""
import collections as C
import datetime as D
import json


class SelectedJSON:
    """Read an allowlisted subtree; skipped values are never decoded or kept.

    In particular user_id values are lexically skipped, including inside the
    selected subtree. Only JSON key names and the requested data are decoded.
    """
    def __init__(self, stream):
        self.stream = stream
        self.char = stream.read(1)

    def step(self):
        self.char = self.stream.read(1)

    def space(self):
        while self.char and self.char.isspace():
            self.step()

    def string(self, keep):
        chars = ['"'] if keep else None
        self.step()
        escaped = False
        while self.char:
            c = self.char
            if keep:
                chars.append(c)
            self.step()
            if not escaped and c == '"':
                return json.loads(''.join(chars)) if keep else None
            escaped = not escaped and c == '\\'
        raise ValueError('unterminated monitor JSON string')

    def value(self, target=()):
        self.space()
        keep = target is not None
        if self.char == '{':
            self.step()
            result = {} if keep else None
            self.space()
            while self.char != '}':
                if self.char != '"':
                    raise ValueError('invalid monitor JSON object')
                key = self.string(keep)
                self.space()
                if self.char != ':':
                    raise ValueError('invalid monitor JSON separator')
                self.step()
                selected = keep and key != 'user_id' and (not target or key == target[0])
                child = self.value(target[1:] if selected and target else () if selected else None)
                if selected:
                    result[key] = child
                self.space()
                if self.char == '}':
                    break
                if self.char != ',':
                    raise ValueError('invalid monitor JSON separator')
                self.step()
                self.space()
            self.step()
            return result
        if self.char == '[':
            self.step()
            result = [] if keep else None
            self.space()
            while self.char != ']':
                child = self.value(() if keep else None)
                if keep:
                    result.append(child)
                self.space()
                if self.char == ']':
                    break
                if self.char != ',':
                    raise ValueError('invalid monitor JSON array')
                self.step()
            self.step()
            return result
        if self.char == '"':
            return self.string(keep)
        chars = [] if keep else None
        while self.char and self.char not in ',}] \t\n\r':
            if keep:
                chars.append(self.char)
            self.step()
        return json.loads(''.join(chars)) if keep else None


def read_selected(path, keys):
    with path.open('r', encoding='utf-8') as stream:
        result = SelectedJSON(stream).value(tuple(keys))
    for key in keys:
        result = result.get(key, {}) if isinstance(result, dict) else {}
    return result


def read_monitors(home):
    root = home / '.claude'
    cache_path = root / 'ai-token-monitor-cache.json'
    hydrated_path = root / 'ai-token-monitor-hydrated.json'
    return (read_selected(cache_path, ('months',)) if cache_path.exists() else {},
            read_selected(hydrated_path, ('providers', 'claude')) if hydrated_path.exists() else {})


def streak_summary(days, as_of):
    days = sorted(set(days))
    best = run = 0
    previous = start = best_start = best_end = None
    for day in days:
        date = D.date.fromisoformat(day)
        if previous is not None and (date - previous).days == 1:
            run += 1
        else:
            run, start = 1, day
        if run > best:
            best, best_start, best_end = run, start, day
        previous = date
    current, today = 0, D.date.fromisoformat(as_of)
    dayset = set(days)
    while today.isoformat() in dayset:
        current += 1
        today -= D.timedelta(days=1)
    return {'usage_days': len(days), 'longest_days': best,
            'longest_start': best_start, 'longest_end': best_end,
            'current_days': current, 'as_of': as_of,
            'tie_rule': 'earliest longest period'}


TOKEN_KEYS = ('input_noncache', 'output', 'cache_write', 'cache_read')


def token_days(daily, tool=None):
    return {day for day, tools in daily.items()
            if any(sum(row.get('tokens', {}).get(k, 0) for k in TOKEN_KEYS) > 0
                   for name, row in tools.items() if tool is None or name == tool)}


def claude_log_days(daily):
    return {day for day, tools in daily.items() if 'claude' in tools}


def usage_scenarios(daily, supplement, history, as_of):
    a = token_days(daily)
    b = a | {day for day, row in supplement.items() if row['raw_total_tokens'] > 0}
    c = b | {day for day, count in history.items() if count > 0}
    return {'token_records_only': streak_summary(a, as_of),
            'with_monitor_cache': streak_summary(b, as_of),
            'with_monitor_and_history': streak_summary(c, as_of)}


def build_backfill(months, hydrated, daily, history, period, stats_evidence=None):
    start, end = period['start'][:10], period['end_exclusive'][:10]
    in_period = lambda d: start <= d < end
    log_days = claude_log_days(daily)
    detailed = {r['date']: r for z in months.values() for r in z.get('daily', [])
                if in_period(r['date'])}
    hydrated = {r['date']: r for r in hydrated if in_period(r['date'])}
    stats_rows = (stats_evidence or {}).get('daily', {})
    supplement = {}
    # Detailed components take precedence over opaque hydrated totals.
    for day in sorted(set(stats_rows) | set(detailed) | set(hydrated)):
        if day in log_days:
            continue
        if day in stats_rows:
            supplement[day] = dict(stats_rows[day])
        elif day in detailed:
            r = detailed[day]
            components = dict(zip(TOKEN_KEYS, (r.get(k, 0) for k in
                             ('input_tokens', 'output_tokens', 'cache_write_tokens', 'cache_read_tokens'))))
            raw = sum(r.get('tokens', {}).values())
            verified = raw == sum(components.values())
            supplement[day] = {'source': 'monitor_cache', 'raw_total_tokens': raw,
                'token_basis': 'includes_cache_read',
                'headline_tokens': sum(components[k] for k in TOKEN_KEYS[:3]) if verified else None,
                'components': components, 'components_reconcile': verified,
                'model_tokens_including_cache_read': r.get('tokens', {}),
                **{k: r.get(k, 0) for k in ('cost_usd', 'messages', 'sessions')}}
        else:
            r = hydrated[day]
            supplement[day] = {'source': 'monitor_hydrated', 'raw_total_tokens': r['total_tokens'],
                'token_basis': 'monitor_total_tokens_unverified_cache_semantics',
                'headline_tokens': None,
                **{k: r.get(k, 0) for k in ('cost_usd', 'messages', 'sessions')}}
    comparisons = {}
    for source, rows in [('monitor_cache', detailed), ('monitor_hydrated', hydrated)]:
        compared = []
        for day in sorted(set(rows) & log_days):
            row, log = rows[day], daily[day]['claude']['tokens']
            head = sum(log[k] for k in TOKEN_KEYS[:3])
            raw = sum(row.get('tokens', {}).values()) if source == 'monitor_cache' else row['total_tokens']
            compared.append({'date': day, 'monitor_raw_tokens': raw,
                             'log_headline_tokens': head, 'log_with_cache_read': head + log['cache_read'],
                             'equals_log_with_cache_read': raw == head + log['cache_read']})
        comparisons[source] = compared
    monthly, first = {}, {}
    for month, data in sorted(months.items()):
        if not (start[:7] <= month <= end[:7]):
            continue
        models = {}
        for model, values in sorted(data.get('model_usage', {}).items()):
            if not any(values.get(k, 0) > 0 for k in ('input_tokens', 'output_tokens', 'cache_read', 'cache_write')):
                continue
            dates = sorted(r['date'] for r in data.get('daily', [])
                           if r.get('tokens', {}).get(model, 0) > 0 and in_period(r['date']))
            row = {'value': dates[0] if dates else month, 'precision': 'day' if dates else 'month',
                   'source': 'monitor_cache_daily' if dates else 'monitor_cache_monthly'}
            if model not in first or row['value'] < first[model]['value']:
                first[model] = row
            missing = sum(r.get('tokens', {}).get(model, 0) for r in data.get('daily', [])
                          if r['date'] not in log_days and r['date'] not in stats_rows and in_period(r['date']))
            models[model] = {'observed_month_components': {k: values.get(k, 0) for k in
                            ('input_tokens', 'output_tokens', 'cache_read', 'cache_write', 'cost_usd')},
                            'first_observed': row,
                            'missing_log_days_tokens_including_cache_read': missing}
        monthly[month] = models
    as_of = (D.date.fromisoformat(end) - D.timedelta(days=1)).isoformat()
    source_summary = {}
    for source, rows in [('claude_stats_cache', stats_rows), ('monitor_cache', detailed), ('monitor_hydrated', hydrated)]:
        dates = sorted(rows)
        source_summary[source] = {'day_count': len(dates), 'first_date': dates[0] if dates else None,
                                  'last_date': dates[-1] if dates else None,
                                  'overlap_log_day_count': len(set(dates) & log_days)}
    cache_hydrated_overlap = []
    for day in sorted(set(detailed) & set(hydrated)):
        raw = sum(detailed[day].get('tokens', {}).values())
        cache_hydrated_overlap.append({'date': day, 'cache_raw_tokens': raw,
                                      'hydrated_raw_tokens': hydrated[day]['total_tokens'],
                                      'equal': raw == hydrated[day]['total_tokens']})
    for model, row in (stats_evidence or {}).get('model_first_observed', {}).items():
        if model not in first or observation_precedes(row, first[model]) or (
                row['value'] == first[model]['value'] and row['precision'] == first[model]['precision']):
            first[model] = dict(row)
    stats_added = sorted(d for d, r in supplement.items() if r['source'] == 'claude_stats_cache')
    return {'schema_version': 1, 'daily': supplement, 'day_count': len(supplement),
            'claude_stats_cache_used': bool(stats_added),
            'stats_cache_supplemented_dates': stats_added,
            'stats_cache_supplemented_range': {'start': stats_added[0], 'end_inclusive': stats_added[-1]} if stats_added else None,
            'stats_cache': stats_evidence or {},
            'source_summary': source_summary,
            'cache_hydrated_overlap': cache_hydrated_overlap,
            'source_day_counts': dict(C.Counter(r['source'] for r in supplement.values())),
            'known_headline_tokens_added': sum(r['headline_tokens'] or 0 for r in supplement.values()),
            'unconverted_raw_tokens_added': sum(r['raw_total_tokens'] for r in supplement.values() if r['headline_tokens'] is None),
            'unconverted_raw_total_semantics': 'Legacy raw numeral sum across heterogeneous source units; not a comparable headline total. Use raw_tokens_by_source instead.',
            'raw_tokens_by_source': {s: sum(r['raw_total_tokens'] for r in supplement.values() if r['source'] == s)
                                    for s in sorted({r['source'] for r in supplement.values()})},
            'ratio_converted_headline_tokens_separate': sum(r.get('ratio_converted_headline_tokens') or 0 for r in supplement.values()),
            'ratio_conversion_estimated': bool(stats_added),
            'monthly_model_usage': monthly, 'model_first_observed': first,
            'overlap_comparison': comparisons,
            'usage_scenarios': usage_scenarios(daily, supplement, history, as_of),
            'usage_scenarios_scope': 'all tools; Claude monitor/history add dates only, never multiply dates',
            'claude_usage_scenarios': usage_scenarios(
                {d: {'claude': rows['claude']} for d, rows in daily.items() if 'claude' in rows},
                supplement, history, as_of),
            'precedence': 'Claude log day > Claude stats-cache > detailed monitor cache > hydrated; no partial-day top-ups',
            'accounting': 'supplement only; not added to project/session/model log totals; monthly evidence is not additive',
            'project_exclusions_applicable': False,
            'limitation': 'Caches have no project attribution; excluded-project activity can remain in the supplement. Stats raw input+output and hydrated unknown totals are never added to actual headline totals; lifetime-ratio conversions remain separate.'}


def observation_precedes(candidate, current):
    if candidate['value'][:7] != current['value'][:7]:
        return candidate['value'][:7] < current['value'][:7]
    if candidate['precision'] != current['precision']:
        return candidate['precision'] == 'day'
    return candidate['value'] < current['value']


def adoption_records(log_first_use, monitor_first_use):
    result = {m: {'value': day, 'precision': 'day', 'source': 'logs'} for m, day in log_first_use.items()}
    for model, row in monitor_first_use.items():
        if model not in result or observation_precedes(row, result[model]):
            result[model] = dict(row)
    return dict(sorted(result.items()))


def backfill_checks(block, daily):
    rows = block['daily']
    return {
        'claude_backfill_no_log_overlap': not (set(rows) & claude_log_days(daily)),
        'claude_backfill_day_count': block['day_count'] == len(rows),
        'claude_backfill_headline_components': all(
            r['headline_tokens'] is None or (
                r['source'] == 'monitor_cache' and
                r['headline_tokens'] == sum(r['components'][k] for k in TOKEN_KEYS[:3]) and
                r['raw_total_tokens'] == sum(r['components'].values())) for r in rows.values()),
        'claude_backfill_separate_totals':
            block['known_headline_tokens_added'] == sum(r['headline_tokens'] or 0 for r in rows.values()) and
            block['unconverted_raw_tokens_added'] == sum(r['raw_total_tokens'] for r in rows.values() if r['headline_tokens'] is None),
        'claude_backfill_unknown_headline_not_invented': all(
            r['headline_tokens'] is None for r in rows.values() if r['source'] == 'monitor_hydrated'),
        'claude_stats_raw_never_actual_headline': all(
            r['headline_tokens'] is None for r in rows.values() if r['source'] == 'claude_stats_cache'),
        'claude_stats_cache_precedes_monitor': all(
            d in claude_log_days(daily) or rows.get(d, {}).get('source') == 'claude_stats_cache'
            for d in block.get('stats_cache', {}).get('daily', {})),
    }
