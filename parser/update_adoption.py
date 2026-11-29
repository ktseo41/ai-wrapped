"""Update the local adoption artifact from observed Claude monitor evidence."""
import argparse
import calendar
import datetime as D
import json
from pathlib import Path

from parse import exclusion_options, load_exclusions
from output_privacy import excluded_names_absent
from claude_backfill import observation_precedes

ROOT = Path(__file__).resolve().parent


def update_adoption(existing, observed):
    result = {model: dict(row) for model, row in existing.items()}
    for model, observation in observed.items():
        if not model.startswith('claude-'):
            continue
        current = result.get(model, {})
        old = current.get('first_use')
        stronger_same_date = (old == observation['value'] and
            observation['source'] == 'claude_stats_cache_daily' and
            current.get('first_use_source', '').startswith('monitor_'))
        if old and not observation_precedes(observation, {'value': old,
                'precision': current.get('first_use_precision', 'day')}) and not stronger_same_date:
            continue
        row = {**current, 'release': current.get('release'),
               'first_use': observation['value'], 'first_use_precision': observation['precision'],
               'first_use_source': observation['source'],
               'first_use_scope': 'Claude cache evidence lacks project exclusions'}
        for stale in ('first_use_label', 'days_range'):
            row.pop(stale, None)
        row['days'] = None
        if observation['precision'] == 'day' and row['release']:
            row['days'] = (D.date.fromisoformat(row['first_use']) - D.date.fromisoformat(row['release'])).days
        elif observation['precision'] == 'month':
            y, m = map(int, row['first_use'].split('-'))
            row['first_use_label'] = f'{y}년 {m}월 중'
            if row['release']:
                released = D.date.fromisoformat(row['release'])
                row['days_range'] = [(D.date(y, m, day) - released).days
                                     for day in (1, calendar.monthrange(y, m)[1])]
        result[model] = row
    return result


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--stats', type=Path, default=ROOT / 'stats.raw.json')
    ap.add_argument('--out', type=Path, default=ROOT / 'adoption.json')
    exclusion_options(ap)
    args = ap.parse_args()
    exclusions = load_exclusions(args.exclude_project, args.exclusions)
    if not args.out.resolve().is_relative_to(ROOT) or args.out.is_symlink():
        ap.error('writes are confined to work/')
    observed = {}
    for data in json.loads(args.stats.read_text()).values():
        for model, row in data.get('claude_backfill', {}).get('model_first_observed', {}).items():
            if model not in observed or row['value'] < observed[model]['value']:
                observed[model] = row
    existing = json.loads(args.out.read_text()) if args.out.exists() else {}
    result = update_adoption(existing, observed)
    if not excluded_names_absent(result, exclusions):
        ap.exit(1, 'validation failed: excluded_names_absent\n')
    temp = args.out.with_suffix(args.out.suffix + '.tmp')
    if temp.is_symlink():
        ap.error('temporary output must not be a symbolic link')
    temp.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n')
    temp.replace(args.out)
    print(json.dumps({'excluded_names_absent': True}))


if __name__ == '__main__':
    main()
