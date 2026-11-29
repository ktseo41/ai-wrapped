"""Read-only Claude Code statistics evidence; never invent daily cache usage."""
import collections as C

from claude_backfill import TOKEN_KEYS, read_selected


def read_stats_cache(home):
    path = home / '.claude' / 'stats-cache.json'
    # Only numeric/date/model aggregates; do not retain longestSession IDs.
    return {key: read_selected(path, (key,)) for key in
            ('version', 'lastComputedDate', 'dailyModelTokens', 'dailyActivity', 'modelUsage')
            } if path.exists() else {}


def build_stats_evidence(cache, daily, period):
    start, end = period['start'][:10], period['end_exclusive'][:10]
    rows = {r['date']: r.get('tokensByModel', {}) for r in cache.get('dailyModelTokens', [])
            if start <= r['date'] < end}
    all_sums = C.Counter()
    for row in cache.get('dailyModelTokens', []):
        all_sums.update(row.get('tokensByModel', {}))
    models, first = {}, {}
    for model, usage in sorted(cache.get('modelUsage', {}).items()):
        components = dict(zip(TOKEN_KEYS, (usage.get(k, 0) for k in
            ('inputTokens', 'outputTokens', 'cacheCreationInputTokens', 'cacheReadInputTokens'))))
        base = components['input_noncache'] + components['output']
        head = base + components['cache_write']
        models[model] = {'components': components, 'daily_raw_sum': all_sums[model],
            'input_plus_output': base, 'headline_tokens': head,
            'daily_equals_input_plus_output': all_sums[model] == base,
            'headline_to_daily_raw_ratio': head / base if base and all_sums[model] == base else None,
            'component_ratios': {k: v / sum(components.values()) if sum(components.values()) else 0
                                 for k, v in components.items()}}
    populated = [m for m, n in all_sums.items() if n > 0]
    verified = bool(populated) and all(models.get(m, {}).get('daily_equals_input_plus_output')
                                      for m in populated)
    selected = {}
    for day, tokens in sorted(rows.items()):
        for model, count in tokens.items():
            if count > 0 and model not in first:
                first[model] = {'value': day, 'precision': 'day', 'source': 'claude_stats_cache_daily'}
        converted = {m: n * models[m]['headline_to_daily_raw_ratio'] for m, n in tokens.items()
                     if m in models and models[m]['headline_to_daily_raw_ratio'] is not None}
        complete = verified and set(converted) == set(tokens)
        selected[day] = {'source': 'claude_stats_cache', 'raw_total_tokens': sum(tokens.values()),
            'token_basis': 'input_plus_output_excludes_both_cache_types' if verified else 'unverified',
            'headline_tokens': None, 'raw_model_tokens': tokens,
            'ratio_converted_model_headline_tokens': converted if complete else {},
            'ratio_converted_headline_tokens': sum(converted.values()) if complete else None,
            'conversion_estimated': complete,
            'conversion_method': 'model lifetime headline/(input+output); daily cache creation is unknown'}
    overlap = []
    for day in sorted(set(rows) & set(daily)):
        if 'claude' not in daily[day]:
            continue
        log = daily[day]['claude']
        components = log['tokens']
        raw = sum(rows[day].values())
        log_io = components['input_noncache'] + components['output']
        head = log_io + components['cache_write']
        overlap.append({'date': day, 'stats_raw_tokens': raw, 'log_input_plus_output': log_io,
            'log_headline_tokens': head, 'log_including_cache_read': head + components['cache_read'],
            'equals_log_input_plus_output': raw == log_io,
            'models': {m: {'stats_raw_tokens': n,
                'log_input_plus_output': sum(log.get('models', {}).get(m, {}).get('tokens', {}).get(k, 0)
                                             for k in ('input_noncache', 'output'))}
                       for m, n in rows[day].items()}})
    dates = sorted(rows)
    activity_dates = sorted({r['date'] for r in cache.get('dailyActivity', [])
                             if start <= r['date'] < end and r.get('messageCount', 0) > 0})
    return {'present': bool(cache), 'last_computed_date': cache.get('lastComputedDate'),
        'daily': selected, 'day_count': len(dates), 'first_date': dates[0] if dates else None,
        'last_date': dates[-1] if dates else None, 'recorded_dates': dates,
        'daily_activity_dates': activity_dates, 'model_usage': models,
        'daily_token_basis_verified': verified,
        'daily_token_basis': 'input+output; cache creation/read excluded' if verified else 'unverified',
        'overlap_comparison': overlap, 'model_first_observed': first,
        'overlap_limitation': 'Sparse surviving logs and project exclusions prevent direct day-total equality; cumulative per-model equality establishes the cache basis.',
        'conversion_limitation': 'Lifetime ratios do not recover measured daily headline tokens. Converted values remain separate from actual totals.'}
