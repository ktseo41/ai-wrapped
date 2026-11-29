"""Period-aware comparisons. Actual headline totals never contain estimates."""
import collections as C
import datetime as D
import statistics

from claude_backfill import TOKEN_KEYS


def headline(tokens):
    return sum(tokens.get(k, 0) for k in TOKEN_KEYS[:3])


def positive(tokens):
    return sum(tokens.get(k, 0) for k in TOKEN_KEYS) > 0


def effective_tokens(data):
    """A separate ledger; do not mutate project/session-attributed actual logs."""
    out = {}
    for day, tools in data.get('daily', {}).items():
        for tool, row in tools.items():
            if not positive(row.get('tokens', {})):
                continue
            out.setdefault(day, {})[tool] = {'headline_tokens': headline(row['tokens']),
                'models': {m: headline(v['tokens']) for m, v in row.get('models', {}).items()},
                'source': 'logs', 'raw_total_tokens': sum(row['tokens'].get(k, 0) for k in TOKEN_KEYS)}
    for day, row in data.get('claude_backfill', {}).get('daily', {}).items():
        if 'claude' in data.get('daily', {}).get(day, {}):
            continue
        head = row['headline_tokens']
        models = {}
        if head is not None:
            raw_models = row.get('model_tokens_including_cache_read', {})
            nonzero = [m for m, n in raw_models.items() if n > 0]
            # Daily component totals do not identify each model's cache share.
            models = {(nonzero[0] if len(nonzero) == 1 else 'unknown(claude_backfill)'): head}
        out.setdefault(day, {})['claude'] = {'headline_tokens': head, 'models': models,
            'source': row['source'], 'raw_total_tokens': row['raw_total_tokens'],
            'ratio_converted_headline_tokens': row.get('ratio_converted_headline_tokens')}
    return dict(sorted(out.items()))


def build_coverage_windows(data, device):
    effective = effective_tokens(data)
    human = data.get('human_prompts_daily', {})
    tools = sorted(set(data.get('tools', {})) | {t for row in human.values() for t in row}
                   | {t for row in effective.values() for t in row})
    windows = {}
    for tool in tools:
        logs = sorted(d for d, rows in data.get('daily', {}).items()
                      if tool in rows and positive(rows[tool]['tokens']))
        tokens = sorted(d for d, rows in effective.items() if tool in rows and rows[tool]['raw_total_tokens'] > 0)
        comparable = sorted(d for d in tokens if effective[d][tool]['headline_tokens'] is not None)
        prompts = sorted(d for d, rows in human.items() if rows.get(tool, 0) > 0)
        source_dates = C.defaultdict(list)
        for day in tokens:
            source_dates[effective[day][tool]['source']].append(day)
        windows[tool] = {'token_start': tokens[0] if tokens else None,
            'token_end_inclusive': tokens[-1] if tokens else None,
            'log_token_start': logs[0] if logs else None,
            'comparable_headline_start': comparable[0] if comparable else None,
            'prompt_start': prompts[0] if prompts else None,
            'prompt_end_inclusive': prompts[-1] if prompts else None,
            'token_recorded_days': len(tokens), 'prompt_recorded_days': len(prompts),
            'token_recorded_months': sorted({d[:7] for d in tokens}),
            'token_sources': {s: {'first_date': ds[0], 'last_date': ds[-1], 'day_count': len(ds)}
                              for s, ds in sorted(source_dates.items())},
            'interpretation': 'Observed dates, not proof of uninterrupted retention. No record is not measured zero.'}
    return {device: windows}


def prompt_months(data):
    year = int(data['period']['start'][:4])
    human = data.get('human_prompts_daily', {})
    tools = sorted(set(data.get('tools', {})) | {t for row in human.values() for t in row})
    monthly = {}
    for n in range(1, 13):
        month = f'{year}-{n:02}'
        counts = {tool: sum(row.get(tool, 0) for d, row in human.items() if d[:7] == month) for tool in tools}
        best = max(counts.values(), default=0)
        winners = sorted(t for t, count in counts.items() if count == best and best)
        monthly[month] = {'by_tool': counts, 'total': sum(counts.values()),
            'top_tool': winners[0] if winners else None, 'top_tools': winners,
            'observed': month <= (D.date.fromisoformat(data['period']['end_exclusive'][:10]) - D.timedelta(days=1)).isoformat()[:7]}
    return {'year': year, 'period': data['period'], 'monthly': monthly,
        'total_by_tool': {t: sum(m['by_tool'][t] for m in monthly.values()) for t in tools},
        'human_only': True, 'automatic_inputs_excluded': True,
        'basis': 'same human prompt selection as habits/topics; Claude projects/history matched per input, not per day; execution metadata first; unknown singleton bursts excluded',
        'cross_device_prompt_dedup_available': False}


def shares(values):
    total = sum(values.values())
    return {k: {'headline_tokens': n, 'share': n / total if total else 0.0}
            for k, n in sorted(values.items())}


def compare_window(ledger, tools, period):
    first = {tool: next((d for d, rows in ledger.items() if tool in rows and
                         rows[tool]['headline_tokens'] is not None), None) for tool in tools}
    if not tools or any(v is None for v in first.values()):
        return {'start': None, 'skipped_reason': 'no comparable headline records for every required tool'}
    start, end = max(first.values()), period['end_exclusive'][:10]
    # Unknown cache units and lifetime conversions cannot enter a fair actual
    # comparison. Choose the tail after the last such observed day.
    incomparable = sorted(d for d, rows in ledger.items() if start <= d < end and
                          any(t in tools and r['headline_tokens'] is None for t, r in rows.items()))
    if incomparable:
        start = (D.date.fromisoformat(incomparable[-1]) + D.timedelta(days=1)).isoformat()
    if start >= end:
        return {'start': None, 'skipped_reason': 'no common tail with comparable actual headline units'}
    monthly = {}
    all_tools, all_models, sources = C.Counter(), C.Counter(), C.Counter()
    for day, rows in ledger.items():
        if not start <= day < end:
            continue
        month = monthly.setdefault(day[:7], {'tools': C.Counter(), 'models': C.Counter()})
        for tool, row in rows.items():
            if row['headline_tokens'] is None:
                continue
            n = row['headline_tokens']
            month['tools'][tool] += n
            month['models'].update(row['models'] or {f'unknown({tool})': n})
            all_tools[tool] += n
            all_models.update(row['models'] or {f'unknown({tool})': n})
            sources[row['source']] += n
    return {'start': start, 'end_exclusive': end, 'required_tools': tools,
        'first_comparable_record_by_tool': first,
        'excluded_incomparable_dates': incomparable,
        'token_basis': 'input_noncache + output + cache_write; cache_read separate; actual only',
        'estimated_tokens_included': False,
        'monthly': {m: {'headline_tokens': sum(v['tools'].values()),
                        'tools': shares(v['tools']), 'models': shares(v['models']),
                        'partial_month': m == start[:7] and start[-2:] != '01' or
                                         m == end[:7] and end[-2:] != '01'} for m, v in sorted(monthly.items())},
        'overall': {'headline_tokens': sum(all_tools.values()), 'tools': shares(all_tools), 'models': shares(all_models)},
        'headline_tokens_by_source': dict(sources),
        'limitation': 'Common observed retention window, not guaranteed full activity. Caches lack project attribution. Multi-model cache days without model components use an unknown model bucket.'}


def fair_compare(data):
    ledger = effective_tokens(data)
    token_tools = sorted({t for rows in ledger.values() for t in rows})
    # The three main coding tools; any other tool with token records is
    # covered by the stricter all-token-tool comparison. Goose has no token
    # telemetry.
    major = [t for t in ('claude', 'codex', 'agy') if t in token_tools]
    result = compare_window(ledger, major or token_tools, data['period'])
    result['major_tool_rule'] = 'Claude Code, Codex, Antigravity when token records exist; Grok included in denominators when observed'
    result['all_token_tools_comparison'] = compare_window(ledger, token_tools, data['period'])
    result['claude_codex_comparison'] = compare_window(ledger,
        [t for t in ('claude', 'codex') if t in token_tools], data['period'])
    return result


def percentile(values, p):
    values = sorted(values)
    position = (len(values) - 1) * p
    lo = int(position)
    hi = min(lo + 1, len(values) - 1)
    return values[lo] + (values[hi] - values[lo]) * (position - lo)


def claude_estimate(data, prompts):
    ledger = effective_tokens(data)
    year = int(data['period']['start'][:4])
    ratios = {}
    for n in range(6, 12):
        month = f'{year}-{n:02}'
        rows = [r['claude'] for d, r in ledger.items() if d[:7] == month and 'claude' in r]
        count = prompts['monthly'][month]['by_tool'].get('claude', 0)
        known = sum(r['headline_tokens'] or 0 for r in rows)
        converted = sum(r.get('ratio_converted_headline_tokens') or 0 for r in rows)
        unknown = sum(r['headline_tokens'] is None for r in rows)
        missing_prompt_days = sorted(d for d, v in data.get('human_prompts_daily', {}).items()
                                    if d[:7] == month and v.get('claude', 0) and 'claude' not in ledger.get(d, {}))
        complete = count > 0 and bool(rows) and not unknown and not missing_prompt_days
        ratios[month] = {'human_prompts': count, 'actual_headline_tokens': known,
            'actual_headline_tokens_per_prompt': known / count if count else None,
            'ratio_is_lower_bound': not complete,
            'ratio_converted_headline_tokens_separate': converted,
            'incomparable_token_days': unknown, 'prompt_days_without_token_records': missing_prompt_days,
            'calibration_ratio': known / count if complete else None}
    values = [r['calibration_ratio'] for r in ratios.values() if r['calibration_ratio'] is not None]
    mean = statistics.mean(values) if len(values) == 6 else None
    cv = statistics.pstdev(values) / mean if mean else None
    result = {'monthly_ratios': ratios, 'coefficient_of_variation': cv,
        'standard_deviation': 'population', 'calibration_requires_all_six_months': True,
        'actual_totals_unchanged': True, 'estimates': {},
        'observed_months_not_estimated': [], 'eligible_months': []}
    observed_values = [r['actual_headline_tokens_per_prompt'] for r in ratios.values()
                       if r['actual_headline_tokens_per_prompt'] is not None]
    observed_mean = statistics.mean(observed_values) if len(observed_values) == 6 else None
    result['observed_lower_bound_ratio_cv'] = statistics.pstdev(observed_values) / observed_mean if observed_mean else None
    result['observed_lower_bound_ratio_cv_is_calibration'] = False
    for n in range(1, 6):
        month = f'{year}-{n:02}'
        count = prompts['monthly'][month]['by_tool'].get('claude', 0)
        if any(d[:7] == month and 'claude' in rows for d, rows in ledger.items()):
            result['observed_months_not_estimated'].append(month)
        elif count:
            result['eligible_months'].append(month)
    if cv is None:
        result['skipped_reason'] = 'six complete comparable monthly headline/prompt ratios unavailable; raw stats tokens, lifetime-ratio conversions and unknown monitor units cannot calibrate an actual-headline estimate'
    elif cv > .5:
        result['skipped_reason'] = 'coefficient_of_variation exceeds 0.5'
    elif not result['eligible_months']:
        result['skipped_reason'] = 'no January-May human-prompt month without actual token records; recorded months are never extrapolated'
    else:
        q25, q75 = percentile(values, .25), percentile(values, .75)
        result['ratio_quartiles'] = {'p25': q25, 'p75': q75, 'method': 'linear interpolation'}
        for month in result['eligible_months']:
            count = prompts['monthly'][month]['by_tool'].get('claude', 0)
            result['estimates'][month] = {'estimated': True, 'human_prompts': count,
                'headline_tokens_range': [count * q25, count * q75]}
    return result


def add_period_analysis(data, device):
    data['coverage_windows'] = build_coverage_windows(data, device)
    data['prompts_by_tool_month'] = prompt_months(data)
    data['fair_compare'] = fair_compare(data)
    data['claude_estimate'] = claude_estimate(data, data['prompts_by_tool_month'])


def comparison_checks(data):
    p = data['prompts_by_tool_month']
    def conserved(window):
        if window.get('start') is None:
            return True
        rows = [window['overall'], *window['monthly'].values()]
        return sum(r['headline_tokens'] for r in window['monthly'].values()) == window['overall']['headline_tokens'] and all(abs(sum(v['headline_tokens'] for v in r['models'].values()) - r['headline_tokens']) < .01
                   and sum(v['headline_tokens'] for v in r['tools'].values()) == r['headline_tokens']
                   and all(abs(sum(v['share'] for v in r[k].values()) - 1) < 1e-9
                           for k in ('tools', 'models') if r['headline_tokens']) for r in rows)
    return {'fair_compare_shares_and_tokens_conserved': conserved(data['fair_compare']) and
                conserved(data['fair_compare']['all_token_tools_comparison']) and
                conserved(data['fair_compare']['claude_codex_comparison']),
        'fair_compare_no_estimates': not data['fair_compare'].get('estimated_tokens_included', False),
        'human_prompt_months_conserved': sum(p['total_by_tool'].values()) ==
                sum(sum(r.values()) for r in data.get('human_prompts_daily', {}).values()),
        'claude_estimates_separate_and_marked': all(r.get('estimated') is True
                for r in data['claude_estimate']['estimates'].values()) and
                not set(data['claude_estimate']['estimates']) & set(data['claude_estimate']['observed_months_not_estimated'])}
