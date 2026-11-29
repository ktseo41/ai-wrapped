"""Conservative, offline projections of legacy aggregate singleton cohorts.

Detection is a heuristic. Subtraction, once a cohort is selected, must be exact:
never allocate a missing join proportionally or use session starts as input hours.
Original device data and the usage/cost ledger are left intact.
"""
import collections as C
import copy
import datetime as D

KST = D.timezone(D.timedelta(hours=9))


def local_time(value):
    try:
        t = D.datetime.fromisoformat(value.replace('Z', '+00:00'))
        return t.astimezone(KST) if t.tzinfo else None
    except (ValueError, TypeError, AttributeError):
        return None


def detect_cohorts(devices):
    """Select legacy unknown-mode model/day cohorts with >=20 starts in an hour.

    All unknown-mode, one-input, single-model sessions on a qualifying KST day
    form the correction cohort. This deliberately includes day-cohort tails;
    strict_window_sessions records how this differs from task 9's input rule.
    Explicit interactive/exec/subagent sessions and already-filtered devices
    never supply the threshold or enter a cohort.
    """
    found, inspected = [], []
    for device, data in devices.items():
        if data.get('human_input_selection_version', 0) >= 3:
            inspected.append({'device': device, 'status': 'already_filtered'})
            continue
        groups = C.defaultdict(list)
        for s in data.get('sessions', []):
            models = s.get('models', [])
            start, end = local_time(s.get('start')), local_time(s.get('end'))
            if (s.get('kind', 'unknown') != 'unknown' or s.get('prompt_count') != 1
                    or s.get('response_count', 0) < 1 or len(models) != 1
                    or models[0].startswith('unknown') or not start or not end or end < start):
                continue
            groups[s['tool'], models[0], start.date().isoformat()].append((start, s))
        selected = C.defaultdict(list)
        strict = C.Counter()
        evidence = C.defaultdict(dict)
        for (tool, model, day), rows in sorted(groups.items()):
            rows.sort(key=lambda row: (row[0], row[1]['id']))
            left, members, peak = 0, set(), 0
            for right, (start, _) in enumerate(rows):
                while (start - rows[left][0]).total_seconds() > 3600:
                    left += 1
                peak = max(peak, right - left + 1)
                if right - left + 1 >= 20:
                    members.update(range(left, right + 1))
            if members:
                selected[tool, model].extend(s for _, s in rows)
                strict[tool, model] += len(members)
                evidence[tool, model][day] = {'sessions': len(rows),
                    'strict_window_sessions': len(members), 'peak_sessions_in_3600s': peak}
        for (tool, model), sessions in sorted(selected.items()):
            found.append({'device': device, 'tool': tool, 'model': model,
                'dates': evidence[tool, model], 'sessions': sessions,
                'strict_window_sessions': strict[tool, model]})
        inspected.append({'device': device, 'status': 'candidates_found' if selected else 'no_qualifying_cohort',
                          'candidate_cohorts': len(selected)})
    return found, inspected


def uncorrected_view(block):
    """Restore recorded offsets for conservation checks on partial projections.

    A retained marginal is allowed to have a larger sum than the corrected
    denominator. Offsets make that gap explicit and testable, not a silent
    disabling of conservation checks. Negative corrected counts are rejected.
    """
    if not block or not block.get('correction_removed'):
        return block
    out = copy.deepcopy(block)
    for row in out.pop('correction_removed'):
        node = out
        for key in row['path'][:-1]:
            node = node[key]
        key, amount = row['path'][-1], row['count']
        if amount < 0 or node[key] < 0:
            raise ValueError('negative delegated correction count')
        node[key] += amount
    return out


def prompt_dates(data, tool, sessions):
    """Only resolve dates forced by session bounds and tool/day capacities.

    For example, when the single-day candidates alone use up a day's prompt
    count for a tool, sessions crossing midnight must have their input on the
    prior day.
    Never assign an unresolved input to its session start date.
    """
    counts, pending = C.Counter(), []
    capacities = {day: row.get(tool, 0) for day, row in data.get('human_prompts_daily', {}).items()}
    for s in sessions:
        first, last = local_time(s['start']).date(), local_time(s['end']).date()
        days = {day for day in capacities if first.isoformat() <= day <= last.isoformat() and capacities[day]}
        if not days:
            return None
        if len(days) == 1:
            counts[next(iter(days))] += 1
        else:
            pending.append(days)
    if any(n > capacities[day] for day, n in counts.items()):
        return None
    while pending:
        rest, progress = [], False
        for days in pending:
            possible = {day for day in days if capacities[day] > counts[day]}
            if not possible:
                return None
            if len(possible) == 1:
                counts[next(iter(possible))] += 1
                progress = True
            else:
                rest.append(possible)
        if not progress:
            return None
        pending = rest
    return counts


def apply_correction(result, devices):
    """Correct merged human metrics only; annotate every unavailable projection."""
    from extra_stats import finish_anger, extra_checks
    from parse import finish_classification, classification_checks
    from coverage_compare import prompt_months, comparison_checks, build_coverage_windows

    if 'delegated_correction' in result:
        raise ValueError('delegated correction already applied')
    cohorts, inspected = detect_cohorts(devices)
    applied, limits, skipped = [], [], []
    # Aliases in merge's cards/extra intentionally share corrected blocks.
    habits = result['cards']['habits']
    original_accounting = copy.deepcopy({k: result[k] for k in
        ('totals', 'costs', 'daily', 'sessions', 'tools', 'models', 'projects', 'device_totals')})
    corrected_daily_devices = copy.deepcopy(devices)

    for cohort in cohorts:
        device, tool, model = (cohort[k] for k in ('device', 'tool', 'model'))
        data, sessions = devices[device], cohort['sessions']
        n = len(sessions)
        model_row = data.get('extra', {}).get('anger', {}).get('by_model', {}).get(model)
        same_model = [s for s in data['sessions'] if model in s.get('models', [])]
        # A whole-model identity is required to link raw singleton sessions to
        # selected human prompts and first-response model counts. No guessed join.
        exact_model = (model_row is not None and model_row['prompt_count'] == n
                       and {s['id'] for s in same_model} == {s['id'] for s in sessions}
                       and all(s['tool'] == tool for s in same_model))
        if not exact_model:
            skipped.append({'device': device, 'tool': tool, 'model': model,
                'sessions': n, 'reason': 'whole-model selected-human-prompt identity unavailable'})
            limits.append({'device': device, 'tool': tool, 'model': model,
                'dimension': 'cohort_human_prompt_join', 'reason': skipped[-1]['reason']})
            continue
        anger_n = model_row['anger_count']
        if not 0 <= anger_n <= n:
            raise ValueError('invalid source model anger counts')
        row = {k: copy.deepcopy(v) for k, v in cohort.items() if k != 'sessions'}
        row.update({'session_count': n, 'human_prompts_removed': n,
            'anger_prompts_removed': anger_n,
            'response_count_histogram': dict(sorted(C.Counter(str(s['response_count']) for s in sessions).items())),
            'classification': 'aggregate_heuristic; execution provenance unavailable',
            'removed': [], 'correction_limits': []})

        def limit(dimension, reason='no cohort attribution in aggregate input'):
            if dimension not in row['correction_limits']:
                row['correction_limits'].append(dimension)
                limits.append({'device': device, 'tool': tool, 'model': model,
                               'dimension': dimension, 'reason': reason})

        def subtract(block, path, amount, scope):
            if not amount:
                return
            node = block
            for key in path[:-1]:
                node = node[key]
            key = path[-1]
            if node[key] < amount:
                raise ValueError('delegated correction exceeds aggregate: ' + scope + '.' + '.'.join(path))
            node[key] -= amount
            record = {'path': list(path), 'count': amount}
            block.setdefault('correction_removed', []).append(record)
            row['removed'].append({'dimension': scope + '.' + '.'.join(path),
                                   'scope': scope, 'path': list(path), 'count': amount})

        # Every candidate's entire start/end range must fit one month before
        # removing a month marginal. Session start alone is insufficient.
        month_set = {local_time(s[k]).strftime('%Y-%m') for s in sessions for k in ('start', 'end')}
        month = next(iter(month_set)) if len(month_set) == 1 else None
        dates = prompt_dates(data, tool, sessions)
        row['input_dates_resolved'] = dict(sorted(dates.items())) if dates is not None else None
        a = result['anger']
        for key, amount in (('prompt_count', n), ('anger_count', anger_n)):
            subtract(a, [key], amount, 'anger')
            subtract(a, ['by_model', model, key], amount, 'anger')
            subtract(a, ['by_tool', tool, key], amount, 'anger')
            if month:
                subtract(a, ['monthly', month, key], amount, 'anger')
            else:
                limit('anger.monthly.' + key)
        if dates is not None:
            for day, count in dates.items():
                subtract(a, ['daily', day, 'prompt_count'], count, 'anger')
                weekday = str(D.date.fromisoformat(day).weekday())
                subtract(a, ['weekday', weekday, 'prompt_count'], count, 'anger')
                subtract(result['human_prompts_daily'], [day, tool], count, 'human_prompts_daily')
                corrected_daily_devices[device]['human_prompts_daily'][day][tool] -= count
        else:
            for dimension in ('anger.daily.prompt_count', 'anger.weekday.prompt_count', 'human_prompts_daily'):
                limit(dimension, 'input dates not uniquely forced by session bounds and daily tool counts')
        for dimension in ('anger.hourly', 'anger.daily.anger_count', 'anger.weekday.anger_count',
                          'anger.previous_ai_tools', 'anger.previous_ai_observed_count',
                          'anger.previous_ai_with_tools_count'):
            limit(dimension)

        for scope in ('topics', 'emotions'):
            block = result.get(scope)
            if not block or scope not in data:
                limit(scope, 'classification missing on source device')
                continue
            subtract(block, ['prompt_count'], n, scope)
            subtract(block, ['by_tool', tool], n, scope)
            if month:
                subtract(block, ['monthly', month], n, scope)
            else:
                limit(scope + '.monthly')
        topics = result.get('topics')
        if topics and 'topics' in data:
            subtract(topics, ['session_count'], n, 'topics')
            # A category count equalling ALL raw inputs for a project proves
            # membership for every selected candidate in that project. Otherwise
            # leave its category contribution untouched, never use proportions.
            raw_project = C.Counter()
            for s in data['sessions']:
                raw_project[s['project']] += s['prompt_count']
            # History-only Claude inputs also enter topic projects but are not
            # session prompts. Include their project counts as an upper bound;
            # equality to session inputs alone would not prove saturation.
            history = data.get('history_inputs', {}).get('claude', {})
            history_projects = history.get('projects')
            unknown_history = ((history.get('count', 0) > 0 or
                data.get('habits', {}).get('claude_history_only', {}).get('prompt_count', 0) > 0)
                and not isinstance(history_projects, dict))
            if isinstance(history_projects, dict):
                raw_project.update(history_projects)
            selected_project = C.Counter(s['project'] for s in sessions)
            for category, source in data['topics']['categories'].items():
                removed = 0
                for project, count in selected_project.items():
                    hits = source['by_project'].get(project, 0)
                    exact = not unknown_history and (hits == raw_project[project] or count == raw_project[project])
                    if exact:
                        amount = count if hits == raw_project[project] else hits
                        subtract(topics, ['categories', category, 'by_project', project], amount, 'topics')
                        removed += amount
                    elif hits:
                        limit('topics.categories.' + category + '.remaining_membership')
                if removed and month:
                    for path in (['prompt_count'], ['by_tool', tool], ['monthly', month, 'prompt_count']):
                        subtract(topics, ['categories', category] + path, removed, 'topics')
                    # If every category member is primary (or every member is
                    # removed), the primary intersection is also identifiable.
                    hits, primaries = source['prompt_count'], source['primary_prompt_count']
                    low, high = max(0, primaries - (hits - removed)), min(primaries, removed)
                    if low == high:
                        for path in (['primary_prompt_count'], ['session_count'],
                                     ['monthly', month, 'primary_prompt_count']):
                            subtract(topics, ['categories', category] + path, low, 'topics')
                    else:
                        limit('topics.categories.' + category + '.primary_and_session_membership')
                elif removed:
                    # Monthly membership must also be attributable; undo this
                    # cohort rather than publishing inconsistent category joins.
                    raise ValueError('category projection requires a single cohort month')
            for dimension in ('topics.categories.primary_prompt_count', 'topics.categories.session_count',
                              'topics.categories.monthly.primary_prompt_count',
                              'topics.context_prompt_count', 'topics.quality_by_device'):
                limit(dimension)
        for dimension in ('emotions.hourly', 'emotions.signals', 'habits.mean_chars',
                'habits.max_chars', 'habits.korean_prompt_count', 'habits.non_korean_prompt_count',
                'habits.thanks_monthly', 'habits.frustration_monthly', 'habits.safe_words_top',
                'time_distribution', 'weekend_ratio.prompt_percent',
                'persona_metrics.late_night_prompt_percent_02_to_05',
                'monthly_prompt_lengths', 'sensitive_top_phrases', 'sensitive_top_phrase_groups',
                'top_slash_commands', 'intent_groups', 'first_last_prompts', 'first_slash_command'):
            limit(dimension)
        subtract(habits, ['prompt_count'], n, 'habits')
        if dates is None:
            limit('prompts_by_tool_month', 'exact daily tool projection unavailable')
        for block in (a, topics, result.get('emotions'), habits):
            if block is not None:
                block['correction_limits'] = sorted(set(block.get('correction_limits', [])) |
                    {v for v in row['correction_limits'] if v.startswith(
                        'anger' if block is a else 'topics' if block is topics else
                        'habits' if block is habits else 'emotions')})
        applied.append(row)

    # An unresolved numerator must not be divided by a newly reduced
    # denominator (that can even produce an anger ratio above one). Retain the
    # source ratio and state its original denominator explicitly instead.
    anger_before = uncorrected_view(result.get('anger'))
    emotions_before = uncorrected_view(result.get('emotions'))
    finish_anger(result['anger']) if result.get('anger') is not None else None
    if applied:
        a = result['anger']
        for dimension in ('daily', 'weekday'):
            for key, bucket in a[dimension].items():
                previous = anger_before[dimension][key]
                if bucket['prompt_count'] != previous['prompt_count']:
                    bucket['anger_ratio'] = previous['anger_ratio']
                    bucket['anger_ratio_denominator'] = previous['prompt_count']
                    bucket['anger_ratio_basis'] = 'retained source observations; cohort anger join unavailable'
            maximum = a['most_angry_' + ('day' if dimension == 'daily' else 'weekday')]
            if maximum:
                key = maximum['day' if dimension == 'daily' else 'weekday']
                maximum.update(a[dimension][key])
    finish_classification(result.get('topics'), result.get('emotions'))
    if applied and emotions_before:
        emotions = result['emotions']
        for name, signal in emotions['signals'].items():
            before = emotions_before['signals'][name]
            signal['prompt_ratio'] = before['prompt_ratio']
            for dimension in ('monthly', 'by_tool'):
                signal[dimension + '_ratio'] = copy.deepcopy(before[dimension + '_ratio'])
        emotions['correction_ratio_denominators'] = {key: copy.deepcopy(emotions_before[key])
            for key in ('prompt_count', 'monthly', 'by_tool')}
    if result.get('topics'):
        t = result['topics']
        t['context_prompt_ratio'] = round(t['context_prompt_count'] / t['prompt_count'], 6) if t['prompt_count'] else 0.0
    # Daily metadata is audit data, not an input day; prompt_months expects just
    # the dated counts. Keep the audit at the root instead.
    result['human_prompts_daily'].pop('correction_removed', None)
    coverage = {k: result['prompts_by_tool_month'].get(k) for k in
                ('coverage_devices', 'missing_devices', 'cross_device_prompt_dedup_available')}
    result['prompts_by_tool_month'] = {**prompt_months(result), **coverage,
        'basis': 'aggregate delegated correction; exact resolved tool/day counts only; partial dimensions listed in delegated_correction.limits'}
    result['coverage_windows'] = {}
    for device, data in corrected_daily_devices.items():
        result['coverage_windows'].update(build_coverage_windows(data, device))
    result['cards']['prompts_by_tool_month'] = result['prompts_by_tool_month']
    result['cards']['coverage_windows'] = result['coverage_windows']
    result['delegated_correction'] = {'applied': applied, 'limits': limits, 'skipped': skipped,
        'complete': not bool(limits),
        'inspected_devices': inspected,
        'policy': {'minimum_sessions': 20, 'window_seconds': 3600,
            'timezone': 'Asia/Seoul', 'group_by': ['device', 'tool', 'model', 'session_start_date'],
            'scope': 'whole model/day cohort around a burst, including tails; not an exact task-9 replay',
            'input_hour_from_session_start': False, 'proportional_allocation': False,
            'source_devices_preserved': True, 'tokens_and_costs_preserved': True}}
    result['correction_limits'] = sorted({row['dimension'] for row in limits})
    result['extra']['correction_limits'] = result['correction_limits']
    result['cards']['correction_limits'] = result['correction_limits']
    result['validation']['correction_conservation_basis'] = (
        'partial marginals: corrected counts + recorded exact correction_removed offsets '
        'must conserve source counts; listed unresolved marginals retain source observations')
    if applied:
        result['uncertainties'] = [message for message in result['uncertainties']
            if message != 'delegated input filtering missing on some devices; reparse sources before using merged human prompt rankings']
        result['uncertainties'].append(
            'aggregate delegated correction is partial: only identified model/day cohorts corrected; '
            'source devices retain original observations; unresolved dimensions are in correction_limits')
    checks = result['validation']['checks']
    if result.get('topics') and result.get('emotions') and result['topics']['coverage_devices'] == result['emotions']['coverage_devices']:
        checks.update(classification_checks(result['topics'], result['emotions']))
    checks.update(extra_checks(result['extra']))
    checks.update(comparison_checks(result))
    checks['delegated_correction_usage_and_cost_preserved'] = all(result[k] == v for k, v in original_accounting.items())
    checks['delegated_correction_source_devices_preserved'] = result['devices'] == devices
    human_removed = sum(r['human_prompts_removed'] for r in applied)
    anger_removed = sum(r['anger_prompts_removed'] for r in applied)
    checks['delegated_correction_counts_conserved'] = (not applied or (
        uncorrected_view(result['anger'])['prompt_count'] - result['anger']['prompt_count'] == human_removed
        and uncorrected_view(result['anger'])['anger_count'] - result['anger']['anger_count'] == anger_removed
        and uncorrected_view(habits)['prompt_count'] - habits['prompt_count'] == human_removed))
    result['validation']['all_passed'] = all(checks.values())
    return result
