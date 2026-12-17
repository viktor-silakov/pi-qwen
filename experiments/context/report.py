#!/usr/bin/env python3
"""Render context benchmark history as a self-contained interactive HTML report."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import statistics
import sys
from urllib.parse import quote

if __package__:
    from .series import classify, gateway_isolated
else:
    from series import classify, gateway_isolated


# First entries are the metrics shown in the chart by default.
METRICS = [
    ('pass_rate', 'Успешность задач', '%', 'up', 'var(--chart-blue)', True),
    ('seconds', 'Время выполнения', 'с', 'down', 'var(--chart-teal)', True),
    ('total_tokens', 'Токены всего', '', 'down', 'var(--chart-violet)', True),
    ('cache_rate', 'Доля чтения из кэша', '%', 'up', 'var(--chart-gold)', True),
    ('passed', 'Задачи пройдены', '', 'up', 'var(--chart-slate)', False),
    ('tasks', 'Задачи всего', '', '', 'var(--chart-indigo)', False),
    ('check_rate', 'Успешность проверок', '%', 'up', 'var(--chart-blue)', False),
    ('checks_passed', 'Проверки пройдены', '', 'up', 'var(--chart-teal)', False),
    ('checks', 'Проверки всего', '', '', 'var(--chart-violet)', False),
    ('input', 'Входные токены без кэша', '', 'down', 'var(--chart-gold)', False),
    ('max_input_tokens', 'Пиковый вход модели', 'токенов', '', 'var(--chart-slate)', False),
    ('output', 'Выходные токены', '', 'down', 'var(--chart-indigo)', False),
    ('cache_read', 'Токены прочитаны из кэша', '', '', 'var(--chart-blue)', False),
    ('cache_write', 'Токены записаны в кэш', '', '', 'var(--chart-teal)', False),
    ('turns', 'Вызовы модели', '', 'down', 'var(--chart-slate)', True),
    ('tool_calls', 'Вызовы инструментов', '', '', 'var(--chart-gold)', False),
    ('bash_calls', 'Вызовы Bash', '', '', 'var(--chart-slate)', False),
    ('bash_successes', 'Успешные вызовы Bash', '', '', 'var(--chart-indigo)', False),
    ('bash_test_runs', 'Запуски тестов из Bash', '', '', 'var(--chart-blue)', False),
    ('bash_test_successes', 'Успешные запуски тестов из Bash', '', '', 'var(--chart-teal)', False),
    ('checkpoint_calls', 'Вызовы step_state', '', '', 'var(--chart-violet)', False),
    ('tool_errors', 'Ошибки инструментов', '', 'down', 'var(--chart-gold)', False),
    ('refusals', 'Отказы модели', '', 'down', 'var(--chart-slate)', False),
    ('errors', 'Ошибки выполнения', '', 'down', 'var(--chart-indigo)', False),
    ('timeouts', 'Тайм-ауты', '', 'down', 'var(--chart-blue)', False),
    ('program_timeouts', 'Тайм-ауты программы', '', 'down', 'var(--chart-teal)', False),
]
DERIVED = {'pass_rate', 'cache_rate', 'passed', 'tasks', 'check_rate', 'checks_passed', 'checks'}
TOOL_COUNT_METRICS = {'checkpoint_calls': 'step_state', 'bash_calls': 'bash'}
PROJECTION_METRICS = {
    'projection_calls': 'Вызовы проекции контекста',
    'projection_changes': 'Изменения контекста проекцией',
}
ENDURANCE_VERSION = re.compile(r'.+\.seed([0-9]{1,2})')
HOST_METRICS = [
    ('samples', 'Замеры', ''),
    ('cpu_avg_pct', 'CPU всего хоста, средняя загрузка', '%'),
    ('cpu_peak_pct', 'CPU всего хоста, пиковая загрузка', '%'),
    ('gpu_avg_pct', 'GPU, средняя загрузка', '%'),
    ('gpu_peak_pct', 'GPU, пиковая загрузка', '%'),
    ('load1_peak', 'Пиковый load average (1 мин)', ''),
    ('swap_peak_mb', 'Пиковый объём swap', 'МБ'),
    ('swap_growth_mb', 'Пиковый прирост swap', 'МБ'),
    ('memory_pressure_peak', 'Пиковое давление на память (macOS)', ''),
    ('gateway_completions', 'Ответы шлюза', ''),
]
CONTEXT_METRICS = [
    ('peak_input_tokens', 'Пиковый вход', 'токенов'),
    ('context_growth_tokens', 'Рост входа между ходами', 'токенов'),
    ('replay_input_tokens', 'Повторная подача входа (оценка)', 'токенов'),
    ('tool_output_bytes', 'Вывод инструментов', 'байт'),
    ('duplicate_tool_output_bytes', 'Повторный вывод инструментов', 'байт'),
    ('repeated_reads', 'Повторные чтения', ''),
    ('unchanged_reads', 'Чтения неизменившихся файлов', ''),
]
SERIES_METRICS = ([(key, label, unit) for key, label, unit, *_ in METRICS if key not in DERIVED]
                  + [metric for metric in CONTEXT_METRICS if metric[0] != 'peak_input_tokens'])
GATEWAY_TOKEN_KEYS = {'total_tokens', 'input', 'output', 'cache_read', 'cache_write', 'max_input_tokens',
                      'context_growth_tokens', 'replay_input_tokens'}
GATEWAY_SERIES_METRICS = [metric for metric in SERIES_METRICS if metric[0] in GATEWAY_TOKEN_KEYS]
# Two-sided 95% critical values for Student's t, indexed by degrees of freedom minus one.
T95 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
       2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
       2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)
SAFE_PATH_PART = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,95}')
ARTIFACT_SUFFIXES = {'.py', '.md', '.txt', '.json', '.jsonl'}


def number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def ratio(numerator, denominator):
    if numerator is not None and denominator:
        return numerator / denominator * 100
    return None


def cache_rate(metrics):
    cache_values = [metrics.get(key) for key in ('cache_read', 'input', 'cache_write')]
    if all(value is not None for value in cache_values):
        return ratio(cache_values[0], sum(cache_values))
    return None


def check_metrics(checks):
    statuses = [check.get('passed') for check in checks]
    passed = sum(status is True for status in statuses) if all(type(s) is bool for s in statuses) else None
    return {'checks': len(checks), 'checks_passed': passed, 'check_rate': ratio(passed, len(checks))}


def load_context_metrics(source):
    if not isinstance(source, dict):
        return {}
    readings = {}
    for key, *_ in CONTEXT_METRICS:
        value = number(source.get(key))
        if value is not None:
            readings[key] = value
    turns = source.get('input_by_turn')
    if isinstance(turns, list) and turns and all(type(value) is int and value >= 0 for value in turns):
        readings.update(input_by_turn=turns, peak_input_tokens=max(turns),
                        context_growth_tokens=sum(max(current - previous, 0) for previous, current in zip(turns, turns[1:])),
                        replay_input_tokens=sum(min(previous, current) for previous, current in zip(turns, turns[1:])))
    return readings


def aggregate_values(values, aggregate=sum):
    return aggregate(values) if values and all(value is not None for value in values) else None


def load_task(task):
    source = task.get('metrics', {})
    metrics = {key: number(source.get(key)) for key, *_ in METRICS
               if key not in DERIVED and key not in TOOL_COUNT_METRICS}
    tools = task.get('tools') or {}
    checks = task.get('checks', [])
    metrics.update(check_metrics(checks))
    metrics['cache_rate'] = cache_rate(metrics)
    metrics.update({key: number(tools.get(tool, 0)) for key, tool in TOOL_COUNT_METRICS.items()})
    metrics.update({key: source[key] for key in PROJECTION_METRICS
                    if type(source.get(key)) is int and source[key] >= 0})
    result = {
        'id': str(task['id']), 'version': str(task['version']), 'passed': task.get('passed'),
        'metrics': metrics, 'checks': checks, 'tools': tools, 'error': task.get('error'),
        'stages': task.get('stages') or [], 'artifacts': task.get('artifacts') or [],
    }
    context_metrics = load_context_metrics(task.get('context_metrics'))
    if context_metrics:
        result['context_metrics'] = context_metrics
        if metrics['max_input_tokens'] is None:
            metrics['max_input_tokens'] = context_metrics.get('peak_input_tokens')
    host = task.get('host')
    if isinstance(host, dict):
        readings = {key: number(host.get(key)) for key, *_ in HOST_METRICS}
        available = {key: value for key, value in readings.items() if value is not None}
        if available:
            result['host'] = available
        completions, turns = available.get('gateway_completions'), metrics['turns']
        if completions is not None and turns is not None and completions > turns:
            result['gateway_completions_exceed_turns'] = True
    return result


def load_run(path):
    raw = json.loads(path.read_text(encoding='utf-8'))
    status = classify(raw)
    tasks = [load_task(task) for task in raw['tasks']]
    metrics = {}
    for key, *_ in METRICS:
        if key not in DERIVED:
            values = [task['metrics'][key] for task in tasks]
            aggregate = max if key == 'max_input_tokens' else sum
            metrics[key] = aggregate_values(values, aggregate)
    for key, *_ in SERIES_METRICS:
        if key not in metrics:
            metrics[key] = aggregate_values([task.get('context_metrics', {}).get(key) for task in tasks])
    statuses = [task['passed'] for task in tasks]
    passed = sum(status is True for status in statuses) if all(type(s) is bool for s in statuses) else None
    metrics.update(tasks=len(tasks), passed=passed, pass_rate=ratio(passed, len(tasks)), cache_rate=cache_rate(metrics))
    metrics.update(check_metrics([check for task in tasks for check in task['checks']]))
    timestamp = datetime.fromisoformat(raw['timestamp'].replace('Z', '+00:00'))
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=timezone.utc)
    model, context = str(raw['model']), raw['context']
    fork = str(raw.get('fork') or model)
    settings = raw.get('settings') or {}
    suite = str(raw.get('suite') or 'smoke')
    harness = str(raw.get('harness', ''))
    effort = settings.get('effort')
    pair_id = raw.get('pair_id')
    round_id = raw.get('round_id')
    comparison_settings = json.loads(json.dumps(settings, sort_keys=True))
    effort_settings = [(key, value) for key, value in comparison_settings.items() if key != 'effort']
    # Only normalize the two documented timing descriptions for the Auto treatment.
    if harness in ("auto", "adaptive-auto") and comparison_settings.get("auto_check") is True:
        del comparison_settings["auto_check"]
        if comparison_settings.get("seconds") == "wall clock for Pi, including in-turn readiness checks; excludes final checks and preflight":
            comparison_settings["seconds"] = "wall clock for the Pi process; excludes checks and preflight"
    group = [suite, model, fork, context, sorted((task['id'], task['version']) for task in tasks)]
    seed = ENDURANCE_VERSION.fullmatch(tasks[0]['version']) if len(tasks) == 1 and tasks[0]['id'] in ('rounds-audit', 'browser-report') else None
    return {
        'key': path.name, 'id': str(raw['id']), 'timestamp': timestamp.astimezone(timezone.utc).isoformat(),
        'model': model, 'fork': fork, 'context': context, 'harness': harness,
        'group': [*group, comparison_settings], 'effort_group': [*group, harness, effort_settings],
        'effort': effort if isinstance(effort, str) and effort else None,
        'pair_id': pair_id if isinstance(pair_id, str) and pair_id else None,
        'round_id': round_id if isinstance(round_id, str) and round_id else None,
        'suite': suite, 'tasks': tasks, 'metrics': metrics, 'settings': settings, 'status': status,
        'gateway_isolated': isinstance(raw.get('settings'), dict) and gateway_isolated(raw),
        **({'endurance_seed': int(seed[1])} if seed else {}),
    }


def load_history(directory):
    runs, warnings = [], []
    for path in sorted(directory.glob('*.json')):
        try:
            runs.append(load_run(path))
        except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError) as error:
            warnings.append(f'{path.name}: {error}')
    return sorted(runs, key=lambda run: (run['timestamp'], run['key'])), warnings


def attach_artifact_links(runs, root, output):
    root = root.resolve()
    for run in runs:
        for task in run['tasks']:
            links = []
            names = task.pop('artifacts')
            for name in names if isinstance(names, list) else []:
                if not isinstance(name, str):
                    continue
                relative = PurePosixPath(name)
                parts = (run['id'], task['id'], *relative.parts)
                if (name != relative.as_posix() or relative.suffix not in ARTIFACT_SUFFIXES
                        or not all(SAFE_PATH_PART.fullmatch(part) for part in parts)):
                    continue
                path = root.joinpath(*parts)
                try:
                    present = path.is_file() and path.resolve() == path
                except (OSError, RuntimeError):
                    present = False
                if present:
                    href = quote(Path(os.path.relpath(path, output.resolve().parent)).as_posix())
                    links.append({'name': name, 'href': href})
            task['artifacts'] = links


def endurance_pairs(runs):
    profiles = ('classic', 'working', 'working-v2', 'adaptive', 'auto', 'adaptive-auto')
    groups = {}
    for run in sorted(runs, key=lambda row: (row['timestamp'], row['key'])):
        if ('endurance_seed' not in run or run['harness'] not in profiles
                or not run['settings'].get('memory') or not run['effort']):
            continue
        key = json.dumps([run['group'], run['pair_id']], sort_keys=True)
        group = groups.setdefault(key, {name: [] for name in profiles})
        group[run['harness']].append(run)
    pairs = [
        {'seed': classic['endurance_seed'], 'classic': classic['key'], 'working': working['key']}
        for matches in groups.values()
        for profile in profiles[1:]
        for classic, working in zip(matches['classic'], matches[profile])
    ]
    return sorted(pairs, key=lambda pair: pair['seed'])


def completed_rounds(runs):
    groups = {}
    for run in runs:
        if run['round_id'] and run['suite'] in {'dev', 'smoke'}:
            groups.setdefault((run['round_id'], run['effort']), []).append(run)

    rounds = []
    for members in groups.values():
        by_suite = {run['suite']: run for run in members}
        if len(members) != 2 or len(by_suite) != 2:
            continue
        dev, smoke = by_suite['dev'], by_suite['smoke']
        if (dev['harness'], dev['group'][1:4], dev['group'][-1]) != (smoke['harness'], smoke['group'][1:4], smoke['group'][-1]):
            continue
        totals = {}
        for key in ('passed', 'tasks', 'checks_passed', 'checks', *(metric[0] for metric in SERIES_METRICS)):
            values = [run['metrics'][key] for run in members]
            aggregate = max if key == 'max_input_tokens' else sum
            totals[key] = aggregate_values(values, aggregate)
        statuses = {run['suite']: run['status'] for run in members}
        rounds.append({
            'members': [dev['key'], smoke['key']], 'harness': dev['harness'], 'effort': dev['effort'],
            'timestamp': min(run['timestamp'] for run in members), 'metrics': totals,
            'group': [dev['group'], smoke['group'], dev['harness']],
            'statuses': statuses,
            'status': next(status for status in ('invalid', 'contended', 'unknown', 'clean') if status in statuses.values()),
            'gateway_isolated': all(run['gateway_isolated'] for run in members),
            'variant_group': [[*run['effort_group'][1:5], run['effort_group'][-1]] for run in (dev, smoke)],
            'task_checks': [[run['suite'], task['id'], task['version'], task['metrics']['checks'] or 0]
                            for run in (dev, smoke) for task in run['tasks']],
        })
    return sorted(rounds, key=lambda round_data: round_data['timestamp'])


def summarize_values(values):
    n = len(values)
    middle = statistics.median(values) if n else None
    result = {'n': n, 'median': middle, 'sd': None, 'cv': None, 'ci': None}
    if n >= 2:
        mean = statistics.mean(values)
        sd = statistics.stdev(values)
        degrees = n - 1
        z = 1.959963984540054
        critical = (T95[degrees - 1] if degrees <= len(T95) else
                    z + (z**3 + z) / (4 * degrees) + (5 * z**5 + 16 * z**3 + 3 * z) / (96 * degrees**2))
        margin = critical * sd / math.sqrt(n)
        result.update(sd=sd, cv=sd / mean * 100 if mean else None, ci=[max(0, mean - margin), mean + margin])
    return result


def summarize_rounds(rounds, *, by_gateway=False):
    metric_definitions = GATEWAY_SERIES_METRICS if by_gateway else SERIES_METRICS
    cohorts = {}
    for item in rounds:
        key = json.dumps(item['variant_group'], sort_keys=True)
        cohorts.setdefault(key, []).append(item)
    summaries = []
    for members in cohorts.values():
        variants, checks_by_task = {}, {}
        for item in members:
            eligible = item['gateway_isolated'] if by_gateway else item['status'] == 'clean'
            if not eligible:
                continue
            variants.setdefault((item['harness'], item['effort']), []).append(item)
            for *task, check_count in item['task_checks']:
                key = tuple(task)
                checks_by_task[key] = max(checks_by_task.get(key, 0), check_count)
        expected_checks = sum(checks_by_task.values())
        summary = []
        for (harness, effort), variant in variants.items():
            measured = [item['metrics'] for item in variant]
            values = {key: summarize_values([item[key] for item in measured if item[key] is not None])
                      for key, *_ in metric_definitions}
            quality = {key: aggregate_values([item[key] for item in measured])
                       for key in ('passed', 'tasks', 'checks_passed', 'checks')}
            quality['expected_checks'] = expected_checks * len(variant)
            summary.append({'harness': harness, 'effort': effort, 'rounds': len(variant),
                            'quality': quality, 'metrics': values})
        summaries.append({
            'configuration': members[-1]['variant_group'], 'timestamp': members[-1]['timestamp'], 'variants': summary,
            'total_rounds': len(members), 'strict_rounds': sum(item['status'] == 'clean' for item in members),
            'gateway_rounds': sum(item['gateway_isolated'] for item in members),
        })
    return sorted(summaries, key=lambda item: item['timestamp'], reverse=True)


def build_report(runs, warnings):
    metrics = [dict(id=key, name=name, unit=unit, direction=direction, color=color, default=default)
               for key, name, unit, direction, color, default in METRICS]
    rounds = completed_rounds(runs)
    payload = json.dumps({'runs': runs, 'rounds': rounds, 'warnings': warnings, 'metrics': metrics,
                          'endurance_pairs': endurance_pairs(runs), 'projection_metrics': PROJECTION_METRICS,
                          'host_metrics': HOST_METRICS, 'context_metrics': CONTEXT_METRICS,
                          'series_metrics': SERIES_METRICS, 'series': summarize_rounds(rounds),
                          'gateway_series_metrics': GATEWAY_SERIES_METRICS,
                          'gateway_series': summarize_rounds(rounds, by_gateway=True)},
                         ensure_ascii=False, allow_nan=False)
    # Keep even user-controlled model names, errors, and settings inside the inert JSON element.
    payload = payload.replace('&', '\\u0026').replace('<', '\\u003c').replace('>', '\\u003e')
    return PAGE.replace('__REPORT_DATA__', payload, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--history', required=True, type=Path, help='directory of run JSON files')
    parser.add_argument('--output', required=True, type=Path, help='HTML output file')
    args = parser.parse_args()
    if not args.history.is_dir():
        parser.error(f'history directory does not exist: {args.history}')
    runs, warnings = load_history(args.history)
    attach_artifact_links(runs, args.history.resolve().parent / 'artifacts', args.output)
    for warning in warnings:
        print(f'Skipped {warning}', file=sys.stderr)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(build_report(runs, warnings), encoding='utf-8')


PAGE = r'''<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light dark">
<title>Контекстный бенчмарк</title>
<script>
const reportTheme = (() => {
  const key = 'context-benchmark-theme';
  const modes = ['system', 'light', 'dark'];
  const scheme = matchMedia('(prefers-color-scheme: dark)');
  let preference = 'system';
  try {
    const stored = localStorage.getItem(key);
    if (modes.includes(stored)) preference = stored;
  } catch {}
  const update = () => {
    const dark = preference === 'dark' || (preference === 'system' && scheme.matches);
    document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  };
  update();
  scheme.addEventListener('change', update);
  return {
    get preference() { return preference; },
    set(value) {
      if (!modes.includes(value)) return;
      preference = value;
      try { localStorage.setItem(key, value); } catch {}
      update();
    },
  };
})();
</script>
<style>
:root {
  color-scheme: light;
  --canvas: #f4f4f1; --paper: #fcfcfa; --ink: #242a2d; --muted: #515a5c; --line: #d9ddda;
  --accent: #2f596a; --focus: #28596f; --better: #245f45; --better-bg: #e5f2e9;
  --worse: #9b3440; --worse-bg: #f9e9e9; --quiet: #eeefeb; --inset: #f5f6f3;
  --selection: #eaf1f3; --warning: #67511f; --warning-bg: #f8efda;
  --chart-blue: #365d92; --chart-teal: #166a73; --chart-violet: #745696;
  --chart-gold: #816528; --chart-slate: #4b5569; --chart-indigo: #5453a2;
  font-family: system-ui, -apple-system, sans-serif; color: var(--ink); background: var(--canvas);
  font-synthesis: none; font-variant-numeric: tabular-nums;
}
:root[data-theme="dark"] {
  color-scheme: dark;
  --canvas: #191d1e; --paper: #222728; --ink: #e5eae8; --muted: #adb9b7; --line: #3b4746;
  --accent: #a0c6d4; --focus: #a0c6d4; --better: #a8dec0; --better-bg: #223a30;
  --worse: #ffc1c5; --worse-bg: #492b30; --quiet: #30393a; --inset: #272e2e;
  --selection: #2b3b43; --warning: #f0d98a; --warning-bg: #40381f;
  --chart-blue: #8cb2e2; --chart-teal: #71c3c9; --chart-violet: #c3a8e6;
  --chart-gold: #dec074; --chart-slate: #a8b5cc; --chart-indigo: #a5a5e8;
}
* { box-sizing: border-box; }
body { margin: 0; }
main { max-width: 1280px; padding: 0 clamp(16px, 4vw, 48px) 48px; margin: 0 auto; }
h1, h2, h3, p { margin: 0; }
h1 { font-size: clamp(2rem, 4vw, 2.75rem); font-weight: 670; letter-spacing: -.045em; line-height: 1.1; }
h2 { font-size: 1.375rem; letter-spacing: -.025em; line-height: 1.25; }
h3 { font-size: 1rem; }
.page-header { display: flex; flex-wrap: wrap; justify-content: space-between; gap: 16px 24px; align-items: end;
  padding: 32px 0 16px; border-bottom: 1px solid var(--line); }
.page-header h1 span { display: block; margin-top: 8px; color: var(--muted); font-size: .875rem;
  font-weight: 520; letter-spacing: 0; overflow-wrap: anywhere; }
.header-actions { display: flex; align-items: end; gap: 16px; }
.header-actions p { color: var(--muted); font-size: .8125rem; padding-bottom: 8px; }
.section-heading { display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 8px 16px; margin-bottom: 12px; }
section { margin-top: 24px; }
.surface { background: var(--paper); border: 1px solid var(--line); border-radius: 8px; padding: clamp(16px, 2.5vw, 24px); }
.filters { display: flex; flex-wrap: wrap; gap: 12px 16px; }
.filters .field { flex: 1 1 112px; }
.filters .run-field { flex: 1.6 1 220px; }
label.field { min-width: 0; display: flex; flex-direction: column; gap: 5px; font-size: .79rem; font-weight: 650; color: var(--muted); }
select { width: 100%; min-height: 36px; padding: 4px 8px; border-radius: 4px; border: 1px solid var(--line);
  font: inherit; font-size: .9rem; color: var(--ink); background: var(--paper); text-overflow: ellipsis; }
:focus-visible { outline: 2px solid var(--focus); outline-offset: 3px; }
.muted { color: var(--muted); }
.small { font-size: .84rem; }
.run-heading { display: flex; justify-content: space-between; align-items: start; flex-wrap: wrap; gap: 12px 24px; }
.run-heading > * { min-width: 0; }
.run-heading p { margin-top: 5px; overflow-wrap: anywhere; }
.cluster { display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center; }
.mono { font-family: ui-monospace, SFMono-Regular, Consolas, monospace; }
.kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(120px, 1fr)); gap: 10px; margin: 18px 0; }
.kpi { display: flex; flex-direction: column; gap: 4px; padding: 8px 12px; border-left: 1px solid var(--line); }
.kpi b { font-size: clamp(1.12rem, 2.7vw, 1.7rem); font-weight: 650; line-height: 1.2; letter-spacing: -.045em; overflow-wrap: anywhere; }
.comparison { display: grid; grid-template-columns: 1fr 1fr; align-items: end; gap: 12px 24px; margin: 20px 0 12px; }
.comparison p { margin-top: 4px; overflow-wrap: anywhere; }
.effort-comparison { display: grid; grid-template-columns: 1fr 1fr; align-items: center; gap: 8px 24px;
  margin: 12px 0; padding: 12px; border: 1px solid var(--line); border-radius: 4px; background: var(--inset); }
.effort-comparison p { margin-top: 4px; overflow-wrap: anywhere; }
.notice { margin: 8px 0; padding: 8px 12px; border-radius: 4px; background: var(--inset); }
.quality-notice { background: var(--warning-bg); color: var(--warning); }
.legend { margin: 10px 0; }
.pill { display: inline-block; border-radius: 5px; padding: 2px 6px; line-height: 1.5; background: var(--quiet); color: var(--muted); white-space: nowrap; }
.better { background: var(--better-bg); color: var(--better); }
.worse { background: var(--worse-bg); color: var(--worse); }
.scroll { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .88rem; }
.metric-table { min-width: 550px; }
.metric-table.with-effort { min-width: 740px; }
.effort-column { background: var(--inset); }
.history-table { min-width: 875px; }
.history-table tr.active { background: var(--selection); }
.history-table th:nth-child(2), .history-table td:nth-child(2),
.history-table th:nth-child(3), .history-table td:nth-child(3) { text-align: left; }
.text-button { padding: 0; border: 0; font: inherit; color: var(--accent); background: transparent;
  cursor: pointer; text-decoration: underline; text-underline-offset: .16em; white-space: nowrap; }
.overview-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.suite-overview { min-width: 0; padding: 16px; }
.suite-overview:only-child { grid-column: 1 / -1; }
.suite-overview h3 { display: flex; justify-content: space-between; gap: 8px; align-items: baseline; }
.suite-overview h3 span { color: var(--muted); font-size: .8125rem; font-weight: 500; }
.suite-overview p { margin: 4px 0 8px; }
.overview-table .text-button { white-space: normal; text-align: left; overflow-wrap: anywhere; }
.overview-table { font-size: .8125rem; }
.overview-table thead { background: transparent; }
.overview-table th, .overview-table td { padding: 8px 4px; }
.round-table { min-width: 690px; }
.endurance-table { min-width: 680px; }
.endurance-table th small, .endurance-table td small { display: block; }
.endurance-table th .cluster { display: flex; }
.series-controls { display: flex; flex-wrap: wrap; gap: 8px 16px; margin-bottom: 12px; }
.series-controls .field { min-width: min(220px, 100%); max-width: 100%; }
.series-controls .series-sample-field { min-width: min(360px, 100%); }
.series-table { min-width: 800px; }
.series-note { margin-top: 8px; }
.compact-metrics .relative { margin-left: 4px; color: var(--muted); font-size: .75rem; }
.compact-metrics .raw-values { display: block; color: var(--muted); font-size: .75rem; margin-bottom: 4px; }
.compact-metrics .pill { font-size: .8125rem; }
#history-rows { margin-top: 14px; }
#history-rows h3 { margin-bottom: 8px; }
th, td { padding: 8px 9px; text-align: left; border-bottom: 1px solid var(--line); }
th { font-weight: 610; }
thead { background: var(--inset); }
thead th { color: var(--muted); font-size: .76rem; text-align: right; line-height: 1.3; }
thead th:first-child, tbody th { text-align: left; }
tbody td { text-align: right; white-space: nowrap; }
tbody tr:last-child > * { border-bottom: 0; }
fieldset { padding: 0; margin: 16px 0 10px; border: 0; }
fieldset legend { font-weight: 650; margin-bottom: 6px; }
#metric-options { display: flex; flex-wrap: wrap; gap: 6px; }
.metric-option { display: inline-flex; align-items: center; gap: 5px; font-size: .77rem; line-height: 1.2;
  padding: 4px 8px; min-height: 28px; background: var(--inset); border: 1px solid var(--line); border-radius: 4px; cursor: pointer; }
.metric-option:has(input:checked) { background: var(--paper); }
.metric-option input { accent-color: var(--series); margin: 0 2px 0 0; }
.swatch { width: 10px; height: 3px; border-radius: 5px; background: var(--series); }
#chart-legend > span { gap: 4px; }
#chart-content { position: relative; margin-top: 10px; }
#chart-content svg { display: block; width: 100%; min-width: 550px; height: auto; }
.axis { fill: var(--muted); font: 12px system-ui, sans-serif; }
.axis.active { fill: var(--accent); font-weight: 650; }
.axis.effort { font-size: 11px; }
.point { cursor: pointer; }
.point:hover .marker, .point:focus-visible .marker { stroke: var(--ink); stroke-width: 3; }
.point:focus { outline: none; }
.tooltip { position: absolute; z-index: 1; background: var(--ink); color: var(--canvas); border-radius: 4px;
  font-size: .81rem; padding: 7px 9px; pointer-events: none; max-width: min(310px, 90%); overflow-wrap: anywhere; white-space: pre-line; }
.task-list { margin-top: 13px; }
details { border-top: 1px solid var(--line); }
summary { padding: 10px 2px; cursor: pointer; font-weight: 580; overflow-wrap: anywhere; }
summary > span { margin-left: 6px; }
summary .pill { font-weight: 500; font-size: .77rem; }
.task-body { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; padding: 4px 2px 16px; }
.task-meta { display: grid; grid-template-columns: repeat(auto-fit, minmax(235px, 1fr)); gap: 12px 20px; }
.task-meta h3 { margin-bottom: 4px; }
.task-meta ul { margin: 0; padding-left: 18px; }
.task-meta li { padding-bottom: 3px; overflow-wrap: anywhere; }
.host-telemetry table { max-width: 440px; font-size: .8125rem; }
.context-telemetry table { max-width: 520px; font-size: .8125rem; }
.context-chart { max-width: 760px; }
.context-chart svg { display: block; width: 100%; min-width: 360px; height: auto; }
.gateway-hint { white-space: normal; }
.overview-table .gateway-hint { display: block; width: fit-content; margin-top: 4px; font-weight: 500; }
.artifact-link { color: var(--accent); text-underline-offset: .16em; }
.error { white-space: pre-wrap; overflow-wrap: anywhere; color: var(--muted); }
pre { margin: 4px 0 12px; padding: 8px; background: var(--inset); overflow: auto; font-size: .85rem; }
.settings { margin-top: 10px; }
[hidden] { display: none !important; }
@media (max-width: 760px) { .overview-grid { grid-template-columns: 1fr; } }
@media (max-width: 600px) {
  .round-table, .round-table tbody { display: block; min-width: 0; }
  .round-table thead { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
  .round-table tbody tr { display: grid; grid-template-columns: 1fr 1fr; gap: 0 8px; padding: 8px 0; border-top: 1px solid var(--line); }
  .round-table tbody th, .round-table tbody td { padding: 4px 0; border: 0; white-space: normal; text-align: left; }
  .round-table [data-column]::before { content: attr(data-column); display: block; color: var(--muted); font-size: .75rem; font-weight: 500; }
}
@media (max-width: 480px) { .kpis { grid-template-columns: 1fr 1fr; } .comparison, .effort-comparison { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<main>
  <header class="page-header"><h1>Контекстный бенчмарк<span id="title-model"></span></h1>
    <div class="header-actions"><p id="history-count"></p><label class="field">Тема<select id="theme">
      <option value="system">Системная</option><option value="light">Светлая</option><option value="dark">Тёмная</option>
    </select></label></div>
  </header>
  <noscript><p>Для работы фильтров и графика включите JavaScript.</p></noscript>
  <section class="surface filters" aria-label="Фильтры истории" id="filters" hidden>
    <label class="field">Набор задач<select id="suite"></select></label>
    <label class="field" id="fork-field">Форк<select id="fork"></select></label>
    <label class="field">Режим<select id="harness"></select></label>
    <label class="field">Effort<select id="effort-filter"></select></label>
    <label class="field">Период<select id="range">
      <option value="0">За всё время</option><option value="10">Последние 10 запусков</option>
      <option value="25">Последние 25 запусков</option><option value="50">Последние 50 запусков</option>
    </select></label>
    <label class="field run-field">Запуск в деталях · UTC<select id="run"></select></label>
  </section>
  <section id="overview" aria-labelledby="overview-title" hidden>
    <div class="section-heading"><h2 id="overview-title">Последние запуски</h2></div><div id="suite-overviews" class="overview-grid"></div>
  </section>
  <section class="surface" id="endurance" aria-labelledby="endurance-title" hidden>
    <div class="section-heading"><h2 id="endurance-title">Длинные задачи</h2>
      <p class="muted small">Classic → другие режимы</p></div>
    <div id="endurance-table" class="scroll"></div>
    <p id="endurance-note" class="muted small series-note"></p>
  </section>
  <section class="surface" id="series" aria-labelledby="series-title" hidden>
    <div class="section-heading"><h2 id="series-title">Сравнение режимов</h2><p id="series-counts" class="muted small"></p></div>
    <div class="series-controls">
      <label class="field series-sample-field">Выборка<select id="series-sample">
        <option value="strict">Строгая · чистые полные раунды</option>
        <option value="gateway">Без лишних ответов шлюза · только качество и токены</option>
      </select></label>
      <label class="field" id="series-configuration-field">Настройки<select id="series-configuration"></select></label>
      <label class="field" id="series-metric-field">Метрика<select id="series-metric"></select></label>
    </div>
    <div id="series-table" class="scroll"></div><p id="series-note" class="muted small series-note"></p>
  </section>
  <section class="surface" id="rounds" aria-labelledby="rounds-title" hidden>
    <div class="section-heading"><h2 id="rounds-title">Полные раунды</h2><p class="muted small">Dev и smoke. Дельты к предыдущему раунду с теми же настройками.</p></div>
    <div id="round-table" class="scroll"></div>
  </section>
  <section class="surface" id="run-detail" aria-labelledby="run-title" hidden>
    <div class="run-heading"><div><h2 id="run-title" tabindex="-1">Метрики запуска</h2><p id="run-meta" class="small muted"></p></div><p class="mono small" id="run-id"></p></div>
    <div id="kpis" class="kpis"></div>
    <p id="checkpoint-note" class="notice small" hidden></p>
    <div class="comparison">
      <div><h3>Предыдущий запуск</h3><p id="previous-run" class="small muted"></p></div>
      <div><label class="field">Базовый запуск · UTC<select id="baseline"></select></label><p id="baseline-state" class="small muted"></p></div>
    </div>
    <p id="quality-note" class="notice quality-notice small" aria-live="polite" hidden></p>
    <div class="effort-comparison" aria-labelledby="effort-title">
      <div><h3 id="effort-title">Сравнение low → high</h3><p id="effort-note" class="small muted"></p></div>
      <label class="field">Другой effort · UTC<select id="effort-reference"></select></label>
    </div>
    <p id="effort-quality-note" class="notice quality-notice small" aria-live="polite" hidden></p>
    <p class="legend small cluster">
      <span class="pill better">▲ улучшение</span><span class="pill worse">▼ регрессия</span>
      <span class="muted">= без изменений · • без оценки · — нет данных</span>
    </p>
    <div id="metrics-table"></div>
    <details class="settings"><summary>Настройки запуска</summary><pre id="settings"></pre></details>
    <details class="settings small"><summary>Как считаются метрики</summary><p class="muted">Пиковый вход включает токены из кэша. Доля чтения из кэша считается от всех входных токенов. Пауза сервера и прогрев могут влиять на время и долю кэша.</p></details>
  </section>
  <section class="surface" id="tasks-section" aria-labelledby="tasks-title" hidden>
    <h2 id="tasks-title">Задачи выбранного запуска</h2><div id="task-list" class="task-list"></div>
  </section>
  <section class="surface" id="history" aria-labelledby="chart-title" hidden>
    <div class="run-heading"><div><h2 id="chart-title">Динамика запусков</h2>
      <p class="muted small">Линии соединяют запуски одного режима с одинаковыми настройками. Шкала 0–100 по минимуму и максимуму каждой метрики. Постоянное значение — 50. Время в UTC.</p>
    </div></div>
    <div id="chart-legend" class="cluster small legend" aria-label="Метрики на графике"></div>
    <details class="settings"><summary>Метрики графика</summary><fieldset><div id="metric-options"></div></fieldset></details>
    <div id="chart-content"></div>
    <div id="history-rows"><h3 id="history-rows-title">Значения по запускам</h3><div id="history-table" class="scroll"></div></div>
  </section>
  <section class="surface" id="empty" hidden>История запусков пока пуста.</section>
  <section class="surface" id="warnings" hidden><h2>Пропущенные файлы истории</h2><ul id="warning-list"></ul></section>
</main>
<script type="application/json" id="report-data">__REPORT_DATA__</script>
<script>
'use strict';
const {runs, rounds, series, warnings, metrics, endurance_pairs: endurancePairs, projection_metrics: projectionMetrics,
  host_metrics: hostMetrics, context_metrics: contextMetrics,
  series_metrics: seriesMetrics, gateway_series: gatewaySeries, gateway_series_metrics: gatewaySeriesMetrics} =
  JSON.parse(document.getElementById('report-data').textContent);
const byId = (id) => document.getElementById(id);
byId('theme').value = reportTheme.preference;
byId('theme').addEventListener('change', event => reportTheme.set(event.target.value));
const models = [...new Set(runs.map(run => run.model))].join(' · ');
byId('title-model').textContent = models;
if (models) document.title += ` · ${models}`;
const element = (tag, text, className) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
};
const metricById = new Map(metrics.map(metric => [metric.id, metric]));
const chosenMetrics = new Set(metrics.filter(metric => metric.default).map(metric => metric.id));
const fraction = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2});
const plurals = new Intl.PluralRules('ru-RU');
const signed = new Intl.NumberFormat('ru-RU', {maximumFractionDigits: 2, signDisplay: 'exceptZero'});
const dateWithTime = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'UTC'
});
const shortDate = new Intl.DateTimeFormat('ru-RU', {day: 'numeric', month: 'short', timeZone: 'UTC'});
const shortTime = new Intl.DateTimeFormat('ru-RU', {hour: '2-digit', minute: '2-digit', second: '2-digit', timeZone: 'UTC'});
const absoluteLabel = (value, unit, formatter = fraction) => Number.isFinite(value)
  ? `${formatter.format(value)}${unit ? ` ${unit}` : ''}` : '—';
const statusLabel = status => ({clean: 'Чистый', unknown: 'Статус неизвестен', contended: 'С помехами', invalid: 'Некорректный'})[status] ?? 'Статус неизвестен';
const replayNote = 'Повторная подача входа оценена по перекрытию объёмов входа соседних ходов.';
const dateLabel = run => `${dateWithTime.format(new Date(run.timestamp))} UTC`;
const effortLabel = effort => effort ?? 'не указан';
const runLabel = run => [dateLabel(run), run.suite, run.harness, effortLabel(run.effort), run.settings.memory, run.id].filter(Boolean).join(' · ');
const compactLabels = new Map();
const duplicateLabels = new Map();
for (const run of runs) {
  const date = `${run.timestamp.slice(8, 10)}.${run.timestamp.slice(5, 7)} ${run.timestamp.slice(11, 19)}`;
  const label = [date, run.suite, run.harness, effortLabel(run.effort)].filter(Boolean).join(' · ');
  compactLabels.set(run.key, label);
  if (!duplicateLabels.has(label)) duplicateLabels.set(label, []);
  duplicateLabels.get(label).push(run.key);
}
const controlRunLabel = run => {
  const label = compactLabels.get(run.key);
  const keys = duplicateLabels.get(label);
  return keys.length > 1 ? `${label} · ${keys.indexOf(run.key) + 1}/${keys.length}` : label;
};
const suiteLabel = suite => ({dev: 'Разработка (dev)', smoke: 'Быстрые проверки (smoke)'})[suite] ?? suite;
const serverState = run => {
  const paused = run.settings?.initial_server_paused;
  const warmup = run.settings?.warmup;
  return [paused === true ? 'сервер был приостановлен' : paused === false ? 'сервер был активен' : 'исходное состояние сервера неизвестно',
    warmup === 'none' || warmup === false ? 'без прогрева' : warmup ? `прогрев ${warmup}` : 'прогрев неизвестен'].join(' · ');
};
const groupKey = run => JSON.stringify(run.group);
const isComparable = (first, second) => groupKey(first) === groupKey(second);
const comparisonReason = 'Совпадают модель, форк, набор и версии задач, размер контекста и все записанные настройки, включая effort, прогрев и состояние сервера.';
const selectedByGroup = new Map();
const selectedEffortReference = new Map();
const identify = value => JSON.stringify(value);
let visibleRuns = runs;
let selectedRun = runs[runs.length - 1];
let renderedTaskRun;

function option(value, label) {
  const item = element('option', label);
  item.value = value;
  return item;
}

function fillOptions(select, options, preferred) {
  select.replaceChildren(...options.map(([value, label]) => option(value, label)));
  if (options.some(([value]) => value === preferred)) select.value = preferred;
}

function filterOptions(select, field, subset, all) {
  const values = [...new Set(subset.map(run => run[field]))].sort((a, b) => a.localeCompare(b));
  fillOptions(select, [['', all], ...values.map(value => [identify(value), value])], select.value);
}

function filteredRuns() {
  const suite = byId('suite').value;
  const forSuite = runs.filter(run => !suite || run.suite === suite);
  filterOptions(byId('fork'), 'fork', forSuite, 'Все форки');
  byId('fork-field').hidden = new Set(forSuite.map(run => run.fork)).size <= 1;
  const fork = byId('fork').value;
  const forFork = forSuite.filter(run => !fork || identify(run.fork) === fork);
  filterOptions(byId('harness'), 'harness', forFork, 'Все варианты');
  const harness = byId('harness').value;
  const forHarness = forFork.filter(run => !harness || identify(run.harness) === harness);
  const effortFilter = byId('effort-filter');
  const observed = new Set(forHarness.map(run => run.effort));
  const efforts = [...new Set(['low', 'high', ...observed])].filter(effort => observed.has(effort));
  fillOptions(effortFilter, [['', 'Все уровни'], ...efforts.map(effort => [identify(effort), effortLabel(effort)])], effortFilter.value);
  const matching = forHarness.filter(run => !effortFilter.value || identify(run.effort) === effortFilter.value);
  const range = Number(byId('range').value);
  visibleRuns = range ? matching.slice(-range) : matching;
  fillOptions(byId('run'), [...visibleRuns].reverse().map(run => [run.key, controlRunLabel(run)]), selectedRun?.key);
  render();
}

function references(run) {
  const related = runs.filter(candidate => isComparable(run, candidate));
  const previous = related[related.indexOf(run) - 1];
  const initial = related.find(candidate => candidate.harness === 'adaptive-auto')
    ?? related.find(candidate => candidate.harness.toLowerCase() === 'classic');
  const preferred = selectedByGroup.get(groupKey(run)) ?? initial?.key ?? '';
  const baseline = byId('baseline');
  fillOptions(baseline, [
    ['', initial ? 'Без базового запуска' : 'Нет сопоставимой базы'],
    ...related.map(candidate => [candidate.key, `${candidate === initial ? 'Первый · ' : ''}${controlRunLabel(candidate)}`]),
  ], preferred);
  baseline.title = comparisonReason;
  return {previous, baseline: related.find(candidate => candidate.key === baseline.value)};
}

function effortComparison(run) {
  const opposite = run.effort === 'low' ? 'high' : run.effort === 'high' ? 'low' : null;
  const group = identify(run.effort_group);
  const samePair = candidate => Boolean(run.pair_id && run.pair_id === candidate.pair_id);
  const distance = candidate => Math.abs(Date.parse(run.timestamp) - Date.parse(candidate.timestamp));
  const candidates = opposite ? runs.filter(candidate => candidate.effort === opposite
    && identify(candidate.effort_group) === group) : [];
  candidates.sort((a, b) => Number(samePair(b)) - Number(samePair(a)) || distance(a) - distance(b)
    || Date.parse(b.timestamp) - Date.parse(a.timestamp));
  const preferred = selectedEffortReference.get(run.key) ?? candidates[0]?.key ?? '';
  const selector = byId('effort-reference');
  selector.disabled = candidates.length === 0;
  fillOptions(selector, [
    ['', candidates.length ? 'Без сравнения low/high' : 'Нет сопоставимого запуска'],
    ...candidates.map(candidate => [candidate.key, `${samePair(candidate) ? 'Парный · ' : ''}${controlRunLabel(candidate)}`]),
  ], preferred);
  const reference = candidates.find(candidate => candidate.key === selector.value);
  const note = byId('effort-note');
  const settingsNote = 'Совпадают режим, модель, форк, набор и версии задач, размер контекста и все записанные настройки, кроме effort.';
  note.title = settingsNote;
  if (!reference) {
    note.textContent = !opposite ? 'Для сравнения нужна запись effort low или high.' : candidates.length
      ? 'Выберите запуск, чтобы увидеть разницу high относительно low.' : `Нет сопоставимого запуска с effort ${opposite}.`;
    return null;
  }
  note.textContent = `${samePair(reference) ? 'Парный замер' : 'Раздельные замеры'}. Разница и проценты относительно low.`;
  return run.effort === 'low' ? {low: run, high: reference} : {low: reference, high: run};
}

function deltaCell(current, reference, metric, showValues = false) {
  const cell = element('td', undefined, showValues ? 'compact-metrics effort-column' : 'compact-metrics');
  if (!Number.isFinite(current) || !Number.isFinite(reference)) {
    const mark = element('span', '—', 'muted');
    mark.title = 'Нет данных для сравнения';
    cell.append(mark);
    return cell;
  }
  const change = current - reference;
  const magnitude = Math.abs(change) < 1e-9 ? 0 : change;
  if (magnitude === 0) {
    const unchanged = element('span', '=', 'muted');
    unchanged.title = 'Без изменений';
    cell.append(unchanged);
    return cell;
  }
  if (showValues) cell.append(element('span', `${absoluteLabel(reference, metric.unit)} → ${absoluteLabel(current, metric.unit)}`, 'raw-values'));
  const favorable = metric.direction === 'up' ? magnitude > 0 : magnitude < 0;
  const kind = metric.direction ? (favorable ? 'better' : 'worse') : '';
  const label = {better: 'Улучшение', worse: 'Регрессия'}[kind] || 'Изменение без оценки';
  const symbol = {better: '▲', worse: '▼'}[kind] || '•';
  const absolute = element('span', `${symbol} ${absoluteLabel(magnitude, metric.unit === '%' ? 'п.п.' : metric.unit, signed)}`, `pill${kind ? ` ${kind}` : ''}`);
  absolute.title = `Абсолютное изменение · ${label}`;
  cell.append(absolute);
  if (reference) {
    const relative = element('span', `(${absoluteLabel(magnitude / reference * 100, '%', signed)})`, 'relative');
    relative.title = 'Относительное изменение';
    cell.append(relative);
  } else {
    absolute.title += ' · при нулевой базе процент не определён';
  }
  return cell;
}

function metricsTable(rows, current, previous, baseline, effortPair) {
  const wrapper = element('div', undefined, 'scroll');
  const table = element('table', undefined, 'metric-table');
  table.classList.toggle('with-effort', Boolean(effortPair));
  const header = table.createTHead().insertRow();
  const columns = [
    ['Метрика'], ['Значение'],
    ...(effortPair ? [['low → high', 'effort-column']] : []),
    ['К предыдущему'], ['К базовому'],
  ];
  for (const [name, style] of columns) {
    const cell = element('th', name, style);
    cell.scope = 'col';
    header.append(cell);
  }
  const body = table.createTBody();
  for (const metric of rows) {
    const row = body.insertRow();
    const name = element('th', metric.name);
    name.scope = 'row';
    const value = current[metric.id];
    const compare = !Object.hasOwn(projectionMetrics, metric.id)
      && (metric.id !== 'seconds' || selectedRun.endurance_seed === undefined);
    row.append(name, element('td', absoluteLabel(value, metric.unit)));
    if (effortPair) {
      const low = compare ? effortPair.low?.metrics[metric.id] : undefined;
      const high = compare ? effortPair.high?.metrics[metric.id] : undefined;
      row.append(deltaCell(high, low, metric, true));
    }
    row.append(deltaCell(value, compare ? previous?.[metric.id] : undefined, metric),
      deltaCell(value, compare ? baseline?.[metric.id] : undefined, metric));
  }
  wrapper.append(table);
  return wrapper;
}

const mainMetrics = new Set(['pass_rate', 'check_rate', 'seconds', 'total_tokens', 'max_input_tokens', 'cache_rate', 'turns', 'bash_calls', 'tool_errors']);

function metricsPanel(rows, current, previous, baseline, effortPair) {
  const panel = document.createDocumentFragment();
  const main = rows.filter(metric => mainMetrics.has(metric.id));
  const extra = rows.filter(metric => !mainMetrics.has(metric.id));
  panel.append(metricsTable(main, current, previous, baseline, effortPair));
  if (extra.length) {
    const all = element('details', undefined, 'settings');
    all.append(element('summary', 'Остальные метрики'), metricsTable(extra, current, previous, baseline, effortPair));
    panel.append(all);
  }
  return panel;
}

function gatewayHint(task) {
  const responses = task.host.gateway_completions;
  const turns = task.metrics.turns;
  const responseWord = {one: 'ответ', few: 'ответа', many: 'ответов', other: 'ответа'}[plurals.select(responses)];
  const turnWord = {one: 'ход', few: 'хода', many: 'ходов', other: 'хода'}[plurals.select(turns)];
  const counts = `${fraction.format(responses)} ${responseWord} шлюза на ${fraction.format(turns)} ${turnWord}`;
  return element('span', `Возможны очередь или повторы · ${counts}`, 'pill gateway-hint');
}

function hostTelemetry(readings, turns) {
  const details = element('details', undefined, 'host-telemetry small');
  const table = element('table');
  table.setAttribute('aria-label', 'Телеметрия хоста');
  const body = table.createTBody();
  const pressureLevels = {1: 'Норма', 2: 'Предупреждение', 4: 'Критическое'};
  const fields = [...hostMetrics];
  if (Number.isFinite(readings.gateway_completions)) fields.push(['turns', 'Ходы модели', '']);
  for (const [key, label, unit] of fields) {
    const value = key === 'turns' ? turns : readings[key];
    if (!Number.isFinite(value)) continue;
    const row = body.insertRow();
    const heading = element('th', label);
    heading.scope = 'row';
    const pressure = key === 'memory_pressure_peak' ? pressureLevels[value] : null;
    row.append(heading, element('td', pressure ? `${pressure} (${value})` : absoluteLabel(value, unit)));
  }
  details.append(element('summary', 'Телеметрия хоста'), table);
  return details;
}

function contextTelemetry(readings, baseline) {
  const details = element('details', undefined, 'context-telemetry small');
  details.append(element('summary', 'Контекст по ходам'));
  if (readings.input_by_turn?.length) {
    const plot = element('div', undefined, 'context-chart scroll');
    const chartSeries = [{values: readings.input_by_turn, label: 'Выбранный запуск', color: 'var(--chart-blue)'}];
    if (baseline?.input_by_turn?.length) {
      chartSeries.push({values: baseline.input_by_turn, label: 'Базовый запуск', color: 'var(--chart-slate)', dashed: true});
    }
    const legend = element('p', undefined, 'legend cluster muted');
    for (const item of chartSeries) {
      const part = element('span', undefined, 'cluster');
      part.style.setProperty('--series', item.color);
      part.append(element('span', undefined, 'swatch'), document.createTextNode(item.label));
      legend.append(part);
    }
    const width = 700, height = 240, left = 64, right = 674, top = 18, bottom = 191;
    const turns = Math.max(...chartSeries.map(item => item.values.length));
    const maximum = chartSeries.reduce((peak, item) => item.values.reduce((high, value) => Math.max(high, value), peak), 1);
    const x = index => turns > 1 ? left + index / (turns - 1) * (right - left) : (left + right) / 2;
    const y = value => bottom - value / maximum * (bottom - top);
    const svg = svgElement('svg', {viewBox: `0 0 ${width} ${height}`, role: 'img', 'aria-label': 'Входные токены модели по ходам'});
    for (const scale of [0, .25, .5, .75, 1]) {
      const value = maximum * scale;
      svg.append(svgElement('line', {x1: left, x2: right, y1: y(value), y2: y(value), stroke: 'var(--line)'}),
        svgElement('text', {x: left - 8, y: y(value) + 4, 'text-anchor': 'end', class: 'axis'}, fraction.format(Math.round(value))));
    }
    const tickStep = Math.max(1, Math.ceil((turns - 1) / 6));
    const turnMarks = new Set([0, turns - 1]);
    for (let index = tickStep; index < turns - tickStep / 2; index += tickStep) turnMarks.add(index);
    for (const index of turnMarks) {
      svg.append(svgElement('text', {x: x(index), y: bottom + 20, 'text-anchor': 'middle', class: 'axis'}, index + 1));
    }
    svg.append(svgElement('text', {x: right, y: bottom + 36, 'text-anchor': 'end', class: 'axis'}, 'Ход'));
    for (const item of chartSeries) {
      const points = item.values.map((value, index) => `${x(index)},${y(value)}`);
      svg.append(svgElement('polyline', {points: points.join(' '), fill: 'none', stroke: item.color,
        'stroke-width': 2.5, 'stroke-dasharray': item.dashed ? '6 4' : 'none', 'stroke-linejoin': 'round'}));
      for (const [index, value] of item.values.entries()) {
        const point = svgElement('circle', {cx: x(index), cy: y(value), r: 3.5, fill: item.color, stroke: 'var(--paper)'});
        point.append(svgElement('title', {}, `${item.label} · ход ${index + 1} · ${fraction.format(value)} токенов`));
        svg.append(point);
      }
    }
    plot.append(svg);
    details.append(legend, plot);
  }
  const table = element('table');
  table.setAttribute('aria-label', 'Показатели контекста');
  const body = table.createTBody();
  for (const [key, title, unit] of contextMetrics) {
    if (!Number.isFinite(readings[key])) continue;
    const row = body.insertRow();
    const heading = element('th', title);
    heading.scope = 'row';
    row.append(heading, element('td', absoluteLabel(readings[key], unit)));
  }
  details.append(table);
  if (Number.isFinite(readings.replay_input_tokens)) details.append(element('p', replayNote, 'muted small series-note'));
  return details;
}

function createTaskDetails(task, previous, baseline, showBash, effortPair) {
  const details = element('details');
  details.dataset.taskId = task.id;
  details.open = task.passed === false || Boolean(task.error);
  const title = element('summary');
  title.append(document.createTextNode(`${task.id} `), element('span', `v${task.version}`, 'mono small muted'));
  const state = task.passed === true ? 'пройдена' : task.passed === false ? 'не пройдена' : 'нет результата';
  title.append(element('span', state, 'pill'));
  if (showBash) title.append(element('span', `Bash · ${absoluteLabel(task.metrics.bash_calls, '')}`, 'pill'));
  if (task.artifacts.length) title.append(element('span', `Файлы · ${fraction.format(task.artifacts.length)}`, 'pill'));
  if (task.gateway_completions_exceed_turns) title.append(gatewayHint(task));
  const body = element('div', undefined, 'task-body');
  if (task.error) body.append(element('p', task.error, 'error small'));
  const meta = element('div', undefined, 'task-meta');
  const checks = element('div');
  checks.append(element('h3', showBash ? 'Финальные проверки' : 'Проверки'));
  const checkList = element('ul', undefined, 'small');
  for (const check of task.checks) {
    const status = check.passed === true ? '✓' : check.passed === false ? '✗' : '—';
    const item = element('li', `${status} ${check.name}`);
    if (check.error) item.append(element('div', check.error, 'error'));
    checkList.append(item);
  }
  checks.append(task.checks.length ? checkList : element('p', 'Нет данных', 'small muted'));
  const tools = element('div');
  tools.append(element('h3', 'Инструменты'));
  const toolList = element('ul', undefined, 'small');
  for (const [tool, count] of Object.entries(task.tools ?? {}).sort(([a], [b]) => a.localeCompare(b))) {
    toolList.append(element('li', `${tool} · ${absoluteLabel(count, '')}`));
  }
  tools.append(toolList.children.length ? toolList : element('p', 'Нет данных', 'small muted'));
  meta.append(checks, tools);
  if (task.id === 'browser-report') {
    const first = task.context_metrics?.input_by_turn?.[0];
    const met = first >= 100000 && first <= 300000;
    meta.append(element('p', `Первый вход · ${absoluteLabel(first, '')} токенов · ${met ? 'в диапазоне 100–300 тыс.' : 'вне целевого диапазона'}`, 'small'));
  }
  if (task.stages.length) {
    const stages = element('div');
    stages.append(element('h3', 'Этапы разработки'));
    const list = element('ul', undefined, 'small');
    for (const stage of task.stages) {
      const phase = /^phase_(\d+)$/.exec(stage.name)?.[1];
      const label = phase ? `Этап ${phase}` : stage.name;
      const status = stage.passed === true ? 'тест пройден' : stage.passed === false ? 'тест не пройден' : 'без результата теста';
      list.append(element('li', `${label} · ${status}`));
    }
    stages.append(list);
    meta.append(stages);
  }
  if (task.artifacts.length) {
    const artifacts = element('div');
    artifacts.append(element('h3', 'Файлы задачи'));
    const list = element('ul', undefined, 'small');
    for (const artifact of task.artifacts) {
      const link = element('a', artifact.name, 'artifact-link mono');
      link.href = artifact.href;
      link.download = '';
      link.target = '_blank';
      link.rel = 'noopener';
      const item = element('li');
      item.append(link);
      list.append(item);
    }
    artifacts.append(list);
    meta.append(artifacts);
  }
  body.append(meta);
  if (task.host) body.append(hostTelemetry(task.host, task.metrics.turns));
  if (task.context_metrics) body.append(contextTelemetry(task.context_metrics, baseline?.context_metrics));
  const projectionRows = ['working', 'working-v2', 'adaptive', 'adaptive-auto'].includes(selectedRun.harness)
    ? Object.entries(projectionMetrics).filter(([id]) => Object.hasOwn(task.metrics, id))
      .map(([id, name]) => ({id, name, unit: '', direction: ''}))
    : [];
  body.append(metricsPanel([...metrics.filter(metric => Object.hasOwn(task.metrics, metric.id)), ...projectionRows], task.metrics,
    previous?.metrics, baseline?.metrics, effortPair));
  details.append(title, body);
  return details;
}

function renderNotices(run, baseline, effortPair) {
  const checkpoint = byId('checkpoint-note');
  checkpoint.hidden = !['state', 'guided'].includes(run.harness);
  const calls = run.metrics.checkpoint_calls;
  checkpoint.textContent = `Контрольные точки доступны в режиме ${run.harness}. Фактические вызовы step_state · ${absoluteLabel(calls, '')}.`;

  const quality = byId('quality-note');
  const current = run.metrics.checks_passed;
  const reference = baseline?.metrics.checks_passed;
  const decreased = Number.isFinite(current) && Number.isFinite(reference) && current < reference;
  quality.hidden = !decreased;
  const compared = run.endurance_seed === undefined ? 'времени и токенов' : 'расхода токенов';
  quality.textContent = decreased ? `В этом запуске пройдено ${fraction.format(current)} проверок, в базовом — ${fraction.format(reference)}. При сравнении ${compared} учитывайте снижение качества.` : '';

  const effortQuality = byId('effort-quality-note');
  const lowChecks = effortPair?.low.metrics.checks_passed;
  const highChecks = effortPair?.high.metrics.checks_passed;
  const effortDecreased = Number.isFinite(lowChecks) && Number.isFinite(highChecks) && highChecks < lowChecks;
  effortQuality.hidden = !effortDecreased;
  effortQuality.textContent = effortDecreased ? `В high пройдено ${fraction.format(highChecks)} проверок, в low — ${fraction.format(lowChecks)}. При сравнении затрат учитывайте снижение качества.` : '';
}

function renderDetail() {
  const {previous, baseline} = references(selectedRun);
  const effortPair = effortComparison(selectedRun);
  const showBash = selectedRun.suite === 'dev';
  byId('run-id').textContent = selectedRun.id;
  byId('run-meta').textContent = [dateLabel(selectedRun),
    suiteLabel(selectedRun.suite), selectedRun.harness, `effort ${effortLabel(selectedRun.effort)}`,
    selectedRun.settings.memory, `контекст ${absoluteLabel(selectedRun.context, 'токенов')}`, statusLabel(selectedRun.status),
    serverState(selectedRun)].filter(Boolean).join(' · ');
  byId('previous-run').textContent = previous ? `${runLabel(previous)} · ${serverState(previous)}` : 'Нет сопоставимого запуска';
  byId('previous-run').title = comparisonReason;
  byId('baseline-state').textContent = baseline ? serverState(baseline) : '';
  byId('baseline-state').hidden = !baseline;
  renderNotices(selectedRun, baseline, effortPair);
  byId('settings').textContent = JSON.stringify(selectedRun.settings, null, 2);
  const kpis = ['pass_rate', 'seconds', 'total_tokens'];
  if (Number.isFinite(selectedRun.metrics.max_input_tokens)) kpis.push('max_input_tokens');
  else kpis.push('cache_rate');
  byId('kpis').replaceChildren(...kpis.map(id => {
    const metric = metricById.get(id);
    const kpi = element('div', undefined, 'kpi');
    kpi.append(element('span', metric.name, 'small muted'),
      element('b', absoluteLabel(selectedRun.metrics[id], metric.unit)));
    return kpi;
  }));
  byId('metrics-table').replaceChildren(metricsPanel(metrics, selectedRun.metrics, previous?.metrics, baseline?.metrics, effortPair));
  const matchingTask = (run, task) => run?.tasks.find(candidate => candidate.id === task.id && candidate.version === task.version);
  const tasks = byId('task-list');
  const openStates = renderedTaskRun === selectedRun.key ? [...tasks.children].map(detail => detail.open) : [];
  const taskDetails = selectedRun.tasks.map((task, index) => {
    const effortTasks = effortPair && {low: matchingTask(effortPair.low, task), high: matchingTask(effortPair.high, task)};
    const detail = createTaskDetails(task, matchingTask(previous, task), matchingTask(baseline, task), showBash, effortTasks);
    detail.open = openStates[index] ?? detail.open;
    return detail;
  });
  tasks.replaceChildren(...(taskDetails.length ? taskDetails : [element('p', 'Нет задач', 'small muted')]));
  renderedTaskRun = selectedRun.key;
}

const svgElement = (tag, attributes, text) => {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
};

function inspectRun(run, taskId) {
  byId('run').value = run.key;
  render();
  const task = taskId && [...byId('task-list').children].find(detail => detail.dataset.taskId === taskId);
  if (task) {
    task.open = true;
    task.querySelector('summary').focus({preventScroll: true});
    task.scrollIntoView({block: 'start'});
  } else {
    byId('run-title').focus({preventScroll: true});
    byId('run-detail').scrollIntoView({block: 'start'});
  }
}

function renderEndurance() {
  const section = byId('endurance');
  section.hidden = !visibleRuns.some(run => run.endurance_seed !== undefined);
  if (section.hidden) return;
  const byKey = new Map(visibleRuns.map(run => [run.key, run]));
  const pairs = endurancePairs.filter(pair => byKey.has(pair.classic) && byKey.has(pair.working));
  const container = byId('endurance-table');
  const note = byId('endurance-note');
  if (!pairs.length) {
    container.replaceChildren();
    note.textContent = 'Среди выбранных запусков нет пары с одинаковым seed и настройками.';
    return;
  }
  const table = element('table', undefined, 'endurance-table');
  table.setAttribute('aria-label', 'Сравнение endurance с Classic');
  const header = table.createTHead().insertRow();
  for (const name of ['Seed и условия', 'Проверки', 'Токены всего', 'Пиковый вход', 'Из кэша', 'Вход без кэша']) {
    const heading = element('th', name);
    heading.scope = 'col';
    header.append(heading);
  }
  const body = table.createTBody();
  for (const pair of pairs) {
    const classic = byKey.get(pair.classic), working = byKey.get(pair.working);
    const row = body.insertRow();
    const title = element('th', `Seed ${pair.seed}`);
    title.scope = 'row';
    const conditions = [classic.tasks[0].id, working.harness, classic.settings.memory, classic.effort, `контекст ${absoluteLabel(classic.context, '')}`];
    title.append(element('small', conditions.join(' · '), 'muted'));
    const statuses = [classic, working].map(run => statusLabel(run.status));
    if ([classic, working].some(run => run.status !== 'clean')) {
      title.append(element('small', statuses[0] === statuses[1] ? statuses[0] : statuses.join(' → '), 'muted'));
    }
    const links = element('small', undefined, 'cluster');
    for (const run of [classic, working]) {
      const button = element('button', run.harness, 'text-button');
      button.type = 'button';
      button.setAttribute('aria-label', `Показать запуск ${runLabel(run)}`);
      button.addEventListener('click', () => inspectRun(run));
      links.append(button);
    }
    title.append(links);
    const score = ({metrics: {checks, checks_passed: passed}}) =>
      checks && Number.isFinite(passed) ? `${fraction.format(passed)}/${fraction.format(checks)}` : '—';
    const checkNames = run => JSON.stringify(run.tasks[0].checks.map(check => check.name).sort());
    const complete = [classic, working].every(run => run.status !== 'invalid' && run.tasks[0].passed && run.metrics.checks > 0)
      && checkNames(classic) === checkNames(working);
    const scores = element('td', `${score(classic)} → ${score(working)}`);
    if (!complete) scores.append(element('small', 'Неполный или различающийся результат', 'muted'));
    row.append(title, scores);
    for (const id of ['total_tokens', 'max_input_tokens', 'cache_read', 'input']) {
      const base = classic.metrics[id], value = working.metrics[id];
      const cell = element('td', `${absoluteLabel(base, '')} → ${absoluteLabel(value, '')}`);
      if (complete && id !== 'cache_read' && base > 0 && Number.isFinite(value)) {
        const delta = (value - base) / base * 100;
        cell.append(element('small', `Δ ${absoluteLabel(delta, '%', signed)}`,
          delta === 0 ? 'muted' : delta < 0 ? 'better' : 'worse'));
      }
      row.append(cell);
    }
  }
  container.replaceChildren(table);
  note.textContent = 'Изменения рассчитаны относительно classic для пар с полным результатом. Помехи и неизвестный статус измерения ограничивают выводы о времени.';
}

function renderOverview() {
  const latest = new Map(visibleRuns.map(run => [run.suite, run]));
  const suites = ['dev', 'smoke', ...latest.keys()].filter((suite, index, list) => latest.has(suite) && list.indexOf(suite) === index);
  byId('overview').hidden = byId('suite').value !== '' || suites.length === 0;
  byId('suite-overviews').replaceChildren(...suites.map(suite => {
    const run = latest.get(suite);
    const panel = element('article', undefined, 'surface suite-overview');
    const title = element('h3', suiteLabel(suite));
    title.append(element('span', `${absoluteLabel(run.metrics.passed, '')} / ${run.tasks.length} задач`));
    const timestamp = element('p', undefined, 'muted small');
    const openRun = element('button', dateLabel(run), 'text-button');
    openRun.type = 'button';
    openRun.addEventListener('click', () => inspectRun(run));
    timestamp.append(openRun, document.createTextNode(` · ${run.harness} · ${effortLabel(run.effort)}`));
    const table = element('table', undefined, 'overview-table');
    const header = table.createTHead().insertRow();
    for (const label of ['Задача', 'Проверки', 'Время', 'Токены']) {
      const cell = element('th', label);
      cell.scope = 'col';
      header.append(cell);
    }
    const body = table.createTBody();
    for (const task of run.tasks) {
      const row = body.insertRow();
      const name = element('th');
      name.scope = 'row';
      const link = element('button', task.id, 'text-button');
      link.type = 'button';
      link.addEventListener('click', () => inspectRun(run, task.id));
      name.append(link);
      if (task.gateway_completions_exceed_turns) name.append(gatewayHint(task));
      const status = task.passed === true ? 'Пройдена' : task.passed === false ? 'Не пройдена' : 'Нет результата';
      const count = element('td', task.metrics.checks ? `${absoluteLabel(task.metrics.checks_passed, '')} / ${task.metrics.checks}` : '—');
      count.title = status;
      if (task.passed === false) count.append(element('span', ' ×', 'muted'));
      row.append(name, count, element('td', absoluteLabel(task.metrics.seconds, 'с')),
        element('td', absoluteLabel(task.metrics.total_tokens, '')));
    }
    panel.append(title, timestamp, table);
    return panel;
  }));
}

function renderRounds() {
  const visibleKeys = new Set(visibleRuns.map(run => run.key));
  const matching = rounds.filter(round => round.members.every(key => visibleKeys.has(key)));
  byId('rounds').hidden = matching.length === 0;
  if (matching.length === 0) return;
  const table = element('table', undefined, 'round-table');
  const header = table.createTHead().insertRow();
  for (const label of ['Начало · UTC', 'Режим', 'Статус', 'Задачи', 'Проверки', 'Время', 'Токены', 'Пиковый вход']) {
    const cell = element('th', label);
    cell.scope = 'col';
    header.append(cell);
  }
  const body = table.createTBody();
  const previousByGroup = new Map();
  for (const round of matching) {
    const group = identify(round.group);
    const previous = previousByGroup.get(group);
    previousByGroup.set(group, round);
    const row = element('tr');
    body.prepend(row);
    const date = element('th', dateWithTime.format(new Date(round.timestamp)));
    date.scope = 'row';
    const values = round.metrics;
    date.dataset.column = 'Начало · UTC';
    const mode = element('td', [round.harness, effortLabel(round.effort), round.group[0].at(-1).memory].filter(Boolean).join(' · '));
    mode.dataset.column = 'Режим';
    const status = element('td', statusLabel(round.status));
    status.dataset.column = 'Статус';
    status.title = Object.entries(round.statuses).map(([suite, value]) => `${suite}: ${statusLabel(value)}`).join(' · ');
    if (round.status !== 'clean') status.append(element('div', 'Вне строгой выборки', 'muted small'));
    row.append(date, mode, status);
    for (const [passed, total, heading] of [['passed', 'tasks', 'Задачи'], ['checks_passed', 'checks', 'Проверки']]) {
      const score = `${absoluteLabel(values[passed], '')} / ${absoluteLabel(values[total], '')}`;
      const reference = previous?.metrics;
      const comparable = Number.isFinite(values[total]) && values[total] === reference?.[total]
        && Number.isFinite(values[passed]) && Number.isFinite(reference[passed]);
      const cell = comparable ? deltaCell(values[passed], reference[passed], metricById.get(passed)) : element('td', score);
      if (comparable) cell.prepend(element('span', score, 'raw-values'));
      cell.dataset.column = heading;
      row.append(cell);
    }
    for (const [id, heading] of [['seconds', 'Время'], ['total_tokens', 'Токены'], ['max_input_tokens', 'Пиковый вход']]) {
      const metric = metricById.get(id);
      const label = absoluteLabel(values[id], metric.unit);
      const reference = previous?.metrics[id];
      const comparable = Number.isFinite(reference) && Number.isFinite(values[id]);
      const cell = comparable ? deltaCell(values[id], reference, metric) : element('td', label);
      if (comparable) cell.prepend(element('span', label, 'raw-values'));
      cell.dataset.column = heading;
      row.append(cell);
    }
  }
  byId('round-table').replaceChildren(table);
}

function selectedSeriesSample() {
  const byGateway = byId('series-sample').value === 'gateway';
  return {byGateway, cohorts: byGateway ? gatewaySeries : series, definitions: byGateway ? gatewaySeriesMetrics : seriesMetrics};
}

function configureSeries() {
  const sample = selectedSeriesSample();
  byId('series-configuration-field').hidden = sample.cohorts.length < 2;
  const configuration = byId('series-configuration');
  const firstAvailable = sample.cohorts.findIndex(cohort => cohort.variants.length);
  fillOptions(configuration, sample.cohorts.map((cohort, index) => {
    const [, , context, , settings] = cohort.configuration[0];
    const fixed = new Map(settings);
    const label = [dateLabel(cohort), absoluteLabel(context, 'токенов'), fixed.get('pi_version'), fixed.get('memory')];
    return [String(index), label.filter(Boolean).join(' · ')];
  }), configuration.value || String(Math.max(0, firstAvailable)));
  fillOptions(byId('series-metric'), sample.definitions.map(([key, name]) => [key, name]), sample.byGateway ? 'total_tokens' : 'seconds');
  renderSeries();
}

function renderSeries() {
  const section = byId('series');
  section.hidden = rounds.length === 0;
  if (section.hidden) return;
  const {byGateway, cohorts, definitions} = selectedSeriesSample();
  const cohort = cohorts[Number(byId('series-configuration').value)];
  byId('series-counts').textContent = `Выбранные настройки · строгая ${cohort.strict_rounds} из ${cohort.total_rounds} полных раундов`
    + (byGateway ? ` · по шлюзу ${cohort.gateway_rounds} из ${cohort.total_rounds}` : '');
  const note = byId('series-note');
  byId('series-metric-field').hidden = !cohort.variants.length;
  if (!cohort.variants.length) {
    byId('series-table').replaceChildren();
    note.textContent = byGateway ? 'Раундов с точным совпадением ответов шлюза и ходов модели пока нет.'
      : 'Чистых раундов пока нет. Статус измерения указан в таблице полных раундов.';
    return;
  }
  const id = byId('series-metric').value;
  const [, , unit] = definitions.find(([key]) => key === id);
  const contextCosts = ['context_growth_tokens', 'replay_input_tokens', 'duplicate_tool_output_bytes', 'unchanged_reads'];
  const direction = metricById.get(id)?.direction ?? (contextCosts.includes(id) ? 'down' : '');
  const rankingMetric = direction ? id : 'total_tokens';
  const qualityRate = (numerator, denominator) => Number.isFinite(numerator) && denominator ? numerator / denominator : -1;
  const ranked = [...cohort.variants].sort((a, b) => {
    const one = a.quality, two = b.quality;
    const taskAdvantage = qualityRate(two.passed, two.tasks) - qualityRate(one.passed, one.tasks);
    const checkAdvantage = qualityRate(two.checks_passed, two.expected_checks) - qualityRate(one.checks_passed, one.expected_checks);
    const resourceAdvantage = (a.metrics[rankingMetric].median ?? Infinity) - (b.metrics[rankingMetric].median ?? Infinity);
    return taskAdvantage || checkAdvantage || (direction === 'up' ? -resourceAdvantage : resourceAdvantage);
  });
  const table = element('table', undefined, 'series-table');
  const header = table.createTHead().insertRow();
  for (const [title, explanation] of [
    ['Режим'], ['n', 'Число полных раундов выборки с этой метрикой'], ['Задачи'], ['Проверки'],
    ['Медиана'], ['SD', 'Выборочное стандартное отклонение'], ['CV', 'Коэффициент вариации'],
    ['95% ДИ среднего', 'Интервал Стьюдента для среднего с нижней границей не меньше нуля'], ['К базе'],
  ]) {
    const cell = element('th', title);
    cell.scope = 'col';
    if (explanation) cell.title = explanation;
    header.append(cell);
  }
  const body = table.createTBody();
  let inferredChecks = false;
  for (const variant of ranked) {
    const row = body.insertRow();
    const name = element('th', `${variant.harness} · ${effortLabel(variant.effort)}`);
    name.scope = 'row';
    const {quality} = variant;
    const observedChecks = quality.checks === quality.expected_checks;
    inferredChecks ||= !observedChecks;
    const checks = quality.expected_checks ? `${absoluteLabel(quality.checks_passed, '')} / ${quality.expected_checks}${observedChecks ? '' : ' *'}` : '—';
    const score = `${absoluteLabel(quality.passed, '')} / ${absoluteLabel(quality.tasks, '')}`;
    const values = variant.metrics[id];
    const sample = values.n === variant.rounds ? `${values.n}` : `${values.n} / ${variant.rounds}`;
    const ci = values.ci ? values.ci.map(value => absoluteLabel(value, '')).join(' … ') : '—';
    const peers = cohort.variants.filter(candidate => candidate.effort === variant.effort);
    const classic = peers.find(candidate => candidate.harness === 'adaptive-auto') ?? peers.find(candidate => candidate.harness === 'classic');
    const comparison = variant === classic ? element('td', 'База', 'muted')
      : deltaCell(values.median, classic?.metrics[id].median, {unit, direction});
    row.append(name, element('td', sample), element('td', score), element('td', checks),
      element('td', absoluteLabel(values.median, unit)), element('td', absoluteLabel(values.sd, '')),
      element('td', absoluteLabel(values.cv, '%')), element('td', ci), comparison);
  }
  byId('series-table').replaceChildren(table);
  const explanation = [];
  if (byGateway) explanation.push('Оценка качества и токенов по точному совпадению ответов шлюза и ходов модели. Допускаются предупреждения о давлении на память.');
  const rankingLabel = rankingMetric === id ? 'медиане метрики' : 'медиане общего числа токенов';
  explanation.push(`Порядок по доле пройденных задач, доле проверок и ${rankingLabel}. База Adaptive + Auto с тем же effort, при отсутствии — Classic.`);
  if (inferredChecks) explanation.push('* Число ожидаемых проверок взято по максимуму для каждой задачи среди раундов этой выборки с теми же настройками.');
  if (id === 'replay_input_tokens') explanation.push(replayNote);
  note.textContent = explanation.join(' ');
}

function renderChart() {
  const container = byId('chart-content');
  const chartRuns = visibleRuns.filter(run => run.suite === selectedRun.suite);
  const chartGroups = chartRuns.map(run => identify([run.group, run.harness]));
  byId('chart-title').textContent = `Динамика · ${suiteLabel(selectedRun.suite)}`;
  const series = metrics.filter(metric => chosenMetrics.has(metric.id) && chartRuns.some(run => Number.isFinite(run.metrics[metric.id])));
  byId('chart-legend').replaceChildren(...series.map(metric => {
    const item = element('span', undefined, 'cluster');
    item.style.setProperty('--series', metric.color);
    item.append(element('span', undefined, 'swatch'), document.createTextNode(metric.name));
    return item;
  }));
  if (!series.length) {
    const message = chosenMetrics.size ? 'Нет значений для выбранных метрик.' : 'Выберите метрики для графика.';
    container.replaceChildren(element('p', message, 'small muted'));
    return;
  }
  const width = 1040, height = 286;
  const left = 47, right = width - 40, top = 16, bottom = height - 59;
  const x = index => chartRuns.length === 1 ? (right + left) / 2 : left + index / (chartRuns.length - 1) * (right - left);
  const y = value => bottom - value / 100 * (bottom - top);
  const svg = svgElement('svg', {viewBox: `0 0 ${width} ${height}`, role: 'group', 'aria-label': 'График нормированных метрик по порядку запусков'});
  for (const tick of [0, 25, 50, 75, 100]) {
    svg.append(svgElement('line', {x1: left, x2: right, y1: y(tick), y2: y(tick), stroke: 'var(--line)'}),
      svgElement('text', {x: left - 9, y: y(tick) + 4, 'text-anchor': 'end', class: 'axis'}, tick));
  }
  const selectedIndex = chartRuns.indexOf(selectedRun);
  svg.append(svgElement('line', {x1: x(selectedIndex), x2: x(selectedIndex), y1: top, y2: bottom, stroke: 'var(--accent)', 'stroke-dasharray': '4 3'}));
  const tickStep = Math.max(1, Math.ceil((chartRuns.length - 1) / 7));
  const ticks = new Set([0, chartRuns.length - 1]);
  const sameDay = chartRuns[0].timestamp.slice(0, 10) === chartRuns.at(-1).timestamp.slice(0, 10);
  const tickDate = sameDay ? shortTime : shortDate;
  for (let index = tickStep; index < chartRuns.length - tickStep / 2; index += tickStep) ticks.add(index);
  for (const index of ticks) {
    const run = chartRuns[index];
    const active = index === selectedIndex ? ' active' : '';
    svg.append(svgElement('text', {x: x(index), y: bottom + 21, 'text-anchor': 'middle',
      class: `axis${active}`}, tickDate.format(new Date(run.timestamp))),
    svgElement('text', {x: x(index), y: bottom + 37, 'text-anchor': 'middle',
      class: `axis effort${active}`}, run.effort ?? '—'));
  }
  const tooltip = element('div', undefined, 'tooltip');
  tooltip.hidden = true;
  const plot = element('div', undefined, 'scroll');
  plot.addEventListener('scroll', () => { tooltip.hidden = true; });
  const points = [];
  const overlappingMarkers = new Map();
  function showPoint(marker, content) {
    tooltip.textContent = content;
    tooltip.hidden = false;
    const target = marker.getBoundingClientRect();
    const chart = container.getBoundingClientRect();
    const center = target.left + target.width / 2 - chart.left;
    const max = container.clientWidth - tooltip.offsetWidth;
    tooltip.style.left = `${Math.max(0, Math.min(center - tooltip.offsetWidth / 2, max))}px`;
    const above = target.top - chart.top - tooltip.offsetHeight - 8;
    const below = target.bottom - chart.top + 8;
    tooltip.style.top = `${above < 2 ? below : above}px`;
  }
  for (const metric of series) {
    const values = chartRuns.map(run => run.metrics[metric.id]).filter(Number.isFinite);
    const minimum = values.reduce((low, value) => Math.min(low, value), Infinity);
    const maximum = values.reduce((high, value) => Math.max(high, value), -Infinity);
    const paths = new Map();
    for (const [index, run] of chartRuns.entries()) {
      const group = chartGroups[index];
      if (!paths.has(group)) paths.set(group, {commands: [], connected: false});
      const path = paths.get(group);
      const value = run.metrics[metric.id];
      if (!Number.isFinite(value)) {
        path.connected = false;
        continue;
      }
      const position = maximum === minimum ? 50 : (value - minimum) / (maximum - minimum) * 100;
      const cx = x(index), cy = y(position);
      path.commands.push(`${path.connected ? 'L' : 'M'} ${cx} ${cy}`);
      path.connected = true;
      const label = `${runLabel(run)} · ${metric.name} ${absoluteLabel(value, metric.unit)}`;
      const tooltipLabel = [runLabel(run), `Контекст ${absoluteLabel(run.context, 'токенов')} · ${serverState(run)}`,
        ...series.map(item => `${item.name} ${absoluteLabel(run.metrics[item.id], item.unit)}`)].join('\n');
      const point = svgElement('g', {class: 'point', tabindex: 0, role: 'button', 'aria-label': label});
      const marker = svgElement('circle', {class: 'marker', cx, cy, r: run === selectedRun ? 5 : 3.5, fill: metric.color, stroke: 'var(--paper)', 'stroke-width': 1.2});
      const markerKey = `${index}:${position.toFixed(5)}`;
      if (!overlappingMarkers.has(markerKey)) overlappingMarkers.set(markerKey, []);
      overlappingMarkers.get(markerKey).push(marker);
      point.append(svgElement('circle', {cx, cy, r: 9, fill: 'transparent'}), marker);
      point.addEventListener('mouseenter', () => showPoint(marker, tooltipLabel));
      point.addEventListener('focus', () => showPoint(marker, tooltipLabel));
      point.addEventListener('mouseleave', () => { tooltip.hidden = true; });
      point.addEventListener('blur', () => { tooltip.hidden = true; });
      const choose = (keyboard) => {
        byId('run').value = run.key;
        render();
        if (keyboard) byId('run').focus();
      };
      point.addEventListener('click', () => choose(false));
      point.addEventListener('keydown', event => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          choose(true);
        }
      });
      points.push(point);
    }
    for (const path of paths.values()) {
      if (path.commands.length > 1) svg.append(svgElement('path', {d: path.commands.join(' '), stroke: metric.color,
        'stroke-width': 2.5, 'stroke-linejoin': 'round', 'stroke-linecap': 'round', fill: 'none'}));
    }
  }
  for (const markers of overlappingMarkers.values()) {
    if (markers.length < 2) continue;
    const increment = Math.min(2.1, 11 / (markers.length - 1));
    for (const [index, marker] of markers.entries()) {
      const radius = Number(marker.getAttribute('r')) + (markers.length - index - 1) * increment;
      marker.setAttribute('r', radius);
      marker.setAttribute('stroke-width', Math.min(1.2, increment / 2));
    }
  }
  svg.append(...points);
  plot.append(svg);
  container.replaceChildren(plot, tooltip);
}

function renderHistoryTable() {
  const columns = [
    ['pass_rate', 'Успешность'], ['seconds', 'Время'], ['total_tokens', 'Токены всего'],
    ['cache_read', 'Чтение кэша'], ['cache_write', 'Запись кэша'], ['turns', 'Вызовы модели'],
    ['tool_errors', 'Ошибки инструментов'],
  ];
  if (selectedRun.suite === 'dev') columns.push(['bash_calls', 'Вызовы Bash']);
  const table = element('table', undefined, 'history-table');
  table.setAttribute('aria-labelledby', 'history-rows-title');
  const header = table.createTHead().insertRow();
  for (const name of ['Запуск · UTC', 'Набор и режим', ...columns.map(([, title]) => title)]) {
    const cell = element('th', name);
    cell.scope = 'col';
    header.append(cell);
  }
  const body = table.createTBody();
  for (const run of [...visibleRuns].reverse()) {
    const row = body.insertRow();
    const heading = element('th');
    heading.scope = 'row';
    const link = element('button', dateWithTime.format(new Date(run.timestamp)), 'text-button');
    link.type = 'button';
    link.setAttribute('aria-label', `Показать запуск ${runLabel(run)}`);
    if (run === selectedRun) {
      row.classList.add('active');
      link.setAttribute('aria-current', 'true');
    }
    link.addEventListener('click', () => inspectRun(run));
    heading.append(link, element('div', run.id, 'mono small muted'));
    const mode = element('td', [run.suite, run.harness, effortLabel(run.effort), run.settings.memory].filter(Boolean).join(' · '));
    mode.append(element('div', statusLabel(run.status), 'muted small'));
    row.append(heading, mode);
    for (const [id] of columns) {
      const metric = metricById.get(id);
      row.append(element('td', absoluteLabel(run.metrics[id], metric.unit)));
    }
  }
  byId('history-table').replaceChildren(table);
}

function render() {
  selectedRun = visibleRuns.find(run => run.key === byId('run').value);
  for (const id of ['run-detail', 'history', 'tasks-section']) byId(id).hidden = !selectedRun;
  byId('empty').hidden = Boolean(selectedRun);
  byId('history-count').textContent = visibleRuns.length === runs.length
    ? `${fraction.format(runs.length)} запусков`
    : `${fraction.format(visibleRuns.length)} из ${fraction.format(runs.length)} запусков`;
  renderOverview();
  renderEndurance();
  renderRounds();
  if (!selectedRun) return;
  renderDetail();
  renderChart();
  renderHistoryTable();
}

for (const metric of metrics) {
  const label = element('label', undefined, 'metric-option');
  label.style.setProperty('--series', metric.color);
  const box = element('input');
  box.type = 'checkbox';
  box.checked = metric.default;
  box.addEventListener('change', () => {
    if (box.checked) chosenMetrics.add(metric.id); else chosenMetrics.delete(metric.id);
    renderChart();
  });
  const swatch = element('span', undefined, 'swatch');
  swatch.setAttribute('aria-hidden', 'true');
  label.append(box, swatch, document.createTextNode(metric.name));
  byId('metric-options').append(label);
}
const suites = [...new Set(runs.map(run => run.suite))];
fillOptions(byId('suite'), [['', 'Все задачи'], ...suites.map(suite => [suite, suiteLabel(suite)])], '');
for (const id of ['suite', 'fork', 'harness', 'effort-filter', 'range']) byId(id).addEventListener('change', filteredRuns);
byId('run').addEventListener('change', render);
byId('baseline').addEventListener('change', () => {
  selectedByGroup.set(groupKey(selectedRun), byId('baseline').value);
  renderDetail();
});
byId('effort-reference').addEventListener('change', () => {
  selectedEffortReference.set(selectedRun.key, byId('effort-reference').value);
  renderDetail();
});
byId('filters').hidden = runs.length === 0;
byId('series-sample').value = 'strict';
byId('series-sample').addEventListener('change', configureSeries);
for (const id of ['series-configuration', 'series-metric']) byId(id).addEventListener('change', renderSeries);
configureSeries();
if (warnings.length) {
  byId('warnings').hidden = false;
  byId('warning-list').append(...warnings.map(warning => element('li', warning)));
}
filteredRuns();
</script>
</body>
</html>
'''


if __name__ == '__main__':
    main()
