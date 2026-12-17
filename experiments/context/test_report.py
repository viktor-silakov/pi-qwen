"""Regression tests for benchmark aggregation and the standalone report payload."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from experiments.context import report  # noqa: E402


def task(task_id, passed, **metrics):
    return {
        'id': task_id,
        'version': '1',
        'passed': passed,
        'checks': [{'name': 'matches', 'passed': passed, 'error': ''}],
        'metrics': metrics,
        'tools': {},
        'error': '',
    }


def record(tasks, **changes):
    return {
        'id': 'run',
        'timestamp': '2026-01-12T12:00:00Z',
        'model': 'qwen4',
        'fork': 'reference',
        'context': 1048576,
        'harness': 'classic',
        'settings': {},
        'tasks': tasks,
        **changes,
    }


class ContextReportTests(unittest.TestCase):
    def test_endurance_pairs_match_exact_settings_and_seed_without_reusing_runs(self):
        settings = {'memory': '24G', 'effort': 'low', 'pi_version': '0.84.2', 'warmup': 'none'}
        with tempfile.TemporaryDirectory() as directory:
            def load(name, harness, seed, *, extra_task=False, version='1', **changes):
                sample = task('rounds-audit', True, total_tokens=100, max_input_tokens=60, cache_read=70, input=20)
                sample['version'] = f'{version}.seed{seed}'
                tasks = [sample, task('ordinary', True)] if extra_task else [sample]
                entry = record(tasks, id=name, suite='dev', harness=harness, settings=settings) | changes
                path = Path(directory) / f'{name}.json'
                path.write_text(json.dumps(entry), encoding='utf-8')
                return report.load_run(path)

            runs = [
                load('a-classic', 'classic', 2),
                load('b-classic', 'classic', 0),
                load('c-classic', 'classic', 0),
                load('d-working', 'working', 0),
                load('e-working', 'working', 0),
                load('f-working', 'working', 2),
                load('g-working-extra', 'working', 0),
                load('h-classic', 'classic', 9),
                load('i-working-memory', 'working', 9, settings={**settings, 'memory': '26G'}),
                load('j-working-effort', 'working', 9, settings={**settings, 'effort': 'high'}),
                load('k-working-warmup', 'working', 9, settings={**settings, 'warmup': 'once'}),
                load('l-working-context', 'working', 9, context=8192),
                load('m-working-version', 'working', 9, version='2'),
                load('n-working-extra-task', 'working', 9, extra_task=True),
                load('p-working-v2', 'working-v2', 0),
                load('q-working-v2', 'working-v2', 2),
                load('r-working-v2-context', 'working-v2', 9, context=8192),
                load('o-working-wrong-pair', 'working', 9, pair_id='another'),
            ]
            auto = load('aa', 'adaptive-auto', 2, settings={**settings, 'auto_check': True,
                'seconds': 'wall clock for Pi, including in-turn readiness checks; excludes final checks and preflight'})
            control = load('control', 'classic', 2, settings={**settings,
                'seconds': 'wall clock for the Pi process; excludes checks and preflight'})
            self.assertEqual(len(report.endurance_pairs([control, auto])), 1)
            self.assertTrue(auto['settings']['auto_check'])
        self.assertNotIn('endurance_seed', next(run for run in runs if run['id'] == 'n-working-extra-task'))
        self.assertEqual(report.endurance_pairs(list(reversed(runs))), [
            {'seed': 0, 'classic': 'b-classic.json', 'working': 'd-working.json'},
            {'seed': 0, 'classic': 'c-classic.json', 'working': 'e-working.json'},
            {'seed': 0, 'classic': 'b-classic.json', 'working': 'p-working-v2.json'},
            {'seed': 2, 'classic': 'a-classic.json', 'working': 'f-working.json'},
            {'seed': 2, 'classic': 'a-classic.json', 'working': 'q-working-v2.json'},
        ])
        encoded = re.search(r'id="report-data">(.*)</script>', report.build_report(runs, [])).group(1)
        self.assertEqual(json.loads(encoded)['endurance_pairs'], report.endurance_pairs(runs))

    def test_projection_counters_preserve_observed_counts_without_chart_metrics(self):
        observed = report.load_task(task('rounds-audit', True, projection_calls=3, projection_changes=0))
        self.assertEqual(observed['metrics']['projection_calls'], 3)
        self.assertEqual(observed['metrics']['projection_changes'], 0)
        unobserved = report.load_task(task('legacy', True, projection_calls=True, projection_changes=-1))
        self.assertFalse(report.PROJECTION_METRICS.keys() & unobserved['metrics'].keys())
        self.assertFalse(report.PROJECTION_METRICS.keys() & {metric[0] for metric in report.METRICS})

    def test_aggregation_uses_total_cache_volume_and_keeps_unknown_totals(self):
        first = task('one', True, input=8, cache_read=40, cache_write=2, seconds=12.5, program_timeouts=0)
        first['tools'] = {'step_state': 2, 'read': 1}
        second = task('two', False, input=40, cache_read=0, cache_write=10, program_timeouts=1, checkpoint_calls=9)
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'run.json'
            file.write_text(json.dumps(record([first, second])), encoding='utf-8')
            run = report.load_run(file)
        self.assertEqual(run['metrics']['cache_rate'], 40)
        self.assertEqual(run['tasks'][0]['metrics']['cache_rate'], 80)
        self.assertEqual(run['metrics']['pass_rate'], 50)
        self.assertEqual(run['metrics']['check_rate'], 50)
        self.assertEqual(run['metrics']['program_timeouts'], 1)
        self.assertEqual(run['metrics']['checkpoint_calls'], 2)
        self.assertEqual([row['metrics']['checkpoint_calls'] for row in run['tasks']], [2, 0])
        self.assertIsNone(run['metrics']['seconds'])
        self.assertIsNone(run['metrics']['max_input_tokens'])

    def test_peak_input_uses_maximum_and_suite_separates_comparisons(self):
        first = task('one', True, max_input_tokens=800)
        first['tools'] = {'bash': 3}
        first['stages'] = [{'name': 'phase_1', 'passed': True}]
        second = task('two', True, max_input_tokens=200, bash_test_successes=2)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'run.json'
            path.write_text(json.dumps(record([first, second], suite='dev')), encoding='utf-8')
            development = report.load_run(path)
            path.write_text(json.dumps(record([first, second])), encoding='utf-8')
            legacy = report.load_run(path)
        self.assertEqual(development['metrics']['max_input_tokens'], 800)
        self.assertEqual(development['metrics']['bash_calls'], 3)
        self.assertEqual(development['tasks'][0]['stages'], first['stages'])
        self.assertEqual(legacy['suite'], 'smoke')
        self.assertNotEqual(development['group'], legacy['group'])

    def test_host_telemetry_keeps_only_supported_finite_measurements(self):
        measured = task('measured', True, seconds=20)
        measured['host'] = {
            'samples': 4, 'cpu_avg_pct': 15.25, 'cpu_peak_pct': 29, 'load1_peak': 1.75,
            'gpu_avg_pct': 55.5, 'gpu_peak_pct': 78,
            'swap_peak_mb': 128, 'swap_growth_mb': 0, 'memory_pressure_peak': 2,
            'private_host_label': 'omitted',
        }
        partial = task('partial', True, seconds=10)
        partial['host'] = {'cpu_avg_pct': '29%', 'cpu_peak_pct': True, 'load1_peak': -1,
                           'swap_peak_mb': float('inf'), 'swap_growth_mb': None, 'samples': 2}
        legacy = task('legacy', True, seconds=15)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'run.json'
            path.write_text(json.dumps(record([measured, partial, legacy])), encoding='utf-8')
            run = report.load_run(path)
            html = report.build_report([run], [])
        self.assertEqual(run['tasks'][0]['host'], {key: value for key, value in measured['host'].items()
                                                  if key != 'private_host_label'})
        self.assertEqual(run['tasks'][1]['host'], {'samples': 2})
        self.assertNotIn('host', run['tasks'][2])
        self.assertNotIn('cpu_peak_pct', run['metrics'])
        self.assertIn('CPU всего хоста, пиковая загрузка', html)
        self.assertIn('GPU, пиковая загрузка', html)
        self.assertNotIn('private_host_label', html)

    def test_gateway_hint_requires_more_responses_than_known_model_turns(self):
        cases = [
            (7, 3, True), (1, 0, True), (3, 3, False), (2, 3, False),
            (7, None, False), (None, 3, False), ('seven', 3, False),
        ]
        for responses, turns, expect_hint in cases:
            with self.subTest(responses=responses, turns=turns):
                source = task('gateway', True, turns=turns)
                source['host'] = {'gateway_completions': responses}
                public = report.load_task(source)
                self.assertEqual(public.get('gateway_completions_exceed_turns', False), expect_hint)
                self.assertEqual(public.get('host', {}).get('gateway_completions'), report.number(responses))
                self.assertNotIn('gateway_completions', public['metrics'])

    def test_context_metrics_preserve_series_and_derive_size_overlap(self):
        sample = task('context', True, turns=4)
        sample['context_metrics'] = {
            'input_by_turn': [800, 1300, 1000, 1600], 'peak_input_tokens': 1200,
            'context_growth_tokens': 700, 'replay_input_tokens': 10,
            'tool_output_bytes': 1600, 'duplicate_tool_output_bytes': 200,
            'repeated_reads': 2, 'unchanged_reads': 1, 'unexpected': 42,
        }
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'run.json'
            path.write_text(json.dumps(record([sample])), encoding='utf-8')
            run = report.load_run(path)
        context = run['tasks'][0]['context_metrics']
        self.assertEqual(context['input_by_turn'], [800, 1300, 1000, 1600])
        self.assertEqual(context['context_growth_tokens'], 1100)
        self.assertEqual(context['replay_input_tokens'], 2800)
        self.assertEqual(run['metrics']['replay_input_tokens'], 2800)
        self.assertEqual(run['metrics']['max_input_tokens'], 1600)
        self.assertEqual(run['metrics']['duplicate_tool_output_bytes'], 200)
        self.assertNotIn('unexpected', context)

    def test_series_measurements_use_only_clean_rounds_and_identical_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            def measured_run(name, group, suite, harness='classic', effort='low', seconds=10, *,
                             checks=2, passed=True, preflight='ready', completions=1, memory='balanced'):
                sample = task(suite, passed, seconds=seconds, turns=1)
                sample['checks'] = [{'name': str(index), 'passed': True, 'error': ''} for index in range(checks)]
                sample['host'] = {'samples': 2, 'gateway_completions': completions, 'memory_pressure_peak': 1}
                run = record([sample], id=name, suite=suite, harness=harness, round_id=group,
                             settings={'effort': effort, 'memory': memory}, host_preflight={'status': preflight})
                file = Path(directory) / f'{name}.json'
                file.write_text(json.dumps(run), encoding='utf-8')
                return report.load_run(file)

            runs = [
                measured_run('a-dev', 'a', 'dev'), measured_run('a-smoke', 'a', 'smoke'),
                measured_run('b-dev', 'b', 'dev', seconds=30, checks=1, passed=False), measured_run('b-smoke', 'b', 'smoke'),
                measured_run('c-dev', 'c', 'dev', harness='guided'), measured_run('c-smoke', 'c', 'smoke', harness='guided'),
                measured_run('d-dev', 'd', 'dev', seconds=900, completions=2), measured_run('d-smoke', 'd', 'smoke'),
                measured_run('e-dev', 'e', 'dev', preflight='unknown'), measured_run('e-smoke', 'e', 'smoke'),
                measured_run('f-dev', 'f', 'dev', memory='large'), measured_run('f-smoke', 'f', 'smoke', memory='large'),
                measured_run('g-dev', 'g', 'dev'),
            ]
        rounds = report.completed_rounds(runs)
        self.assertEqual([item['status'] for item in rounds], ['clean', 'clean', 'clean', 'contended', 'unknown', 'clean'])
        self.assertEqual(rounds[3]['statuses'], {'dev': 'contended', 'smoke': 'clean'})
        series = report.summarize_rounds(rounds)
        self.assertEqual(len(series), 2)
        mixed = next(item for item in series if len(item['variants']) == 2)
        self.assertEqual(mixed['total_rounds'], 5)
        self.assertEqual(mixed['strict_rounds'], 3)
        classic = next(item for item in mixed['variants'] if item['harness'] == 'classic')
        self.assertEqual(classic['quality'], {'passed': 3, 'tasks': 4, 'checks_passed': 7, 'checks': 7, 'expected_checks': 8})
        stats = classic['metrics']['seconds']
        self.assertEqual(stats['n'], 2)
        self.assertEqual(stats['median'], 30)
        self.assertAlmostEqual(stats['sd'], 14.1421356)
        self.assertAlmostEqual(stats['cv'], 47.1404521)
        self.assertAlmostEqual(stats['ci'][1], 157.06)
        self.assertEqual(stats['ci'][0], 0)
        self.assertEqual(classic['metrics']['replay_input_tokens']['n'], 0)
        guided = next(item for item in mixed['variants'] if item['harness'] == 'guided')
        self.assertIsNone(guided['metrics']['seconds']['ci'])

    def test_gateway_sample_is_separate_from_strict_and_contains_token_statistics_only(self):
        base_counts = {'input': 60, 'output': 10, 'cache_read': 40, 'cache_write': 5, 'turns': 3,
                       'tool_calls': 4, 'tool_errors': 1, 'refusals': 0, 'errors': 0, 'timeouts': 0}
        with tempfile.TemporaryDirectory() as directory:
            runs = []
            rows = [(1, 1, 0, '24G'), (2, 1, 0, '24G'), (3, 2, 0, '24G'), (4, 1, 1, '24G'),
                    (5, 2, 0, '26G'), (6, 1, 1, '32G')]
            for index, pressure, extra_responses, memory in rows:
                for suite in ('dev', 'smoke'):
                    sample = task(suite, True, seconds=index * 10, total_tokens=index * 100, **base_counts)
                    sample['host'] = {'samples': 2, 'gateway_completions': 3 + extra_responses,
                                      'memory_pressure_peak': pressure}
                    run = record([sample], id=f'{index}-{suite}', suite=suite, round_id=f'round-{index}',
                                 settings={'effort': 'low', 'initial_server_paused': False, 'memory': memory},
                                 host_preflight={'status': 'ready'})
                    file = Path(directory) / f'{run["id"]}.json'
                    file.write_text(json.dumps(run), encoding='utf-8')
                    runs.append(report.load_run(file))
        rounds = report.completed_rounds(runs)
        self.assertEqual([item['status'] for item in rounds], ['clean', 'clean', *(['contended'] * 4)])
        self.assertEqual([item['gateway_isolated'] for item in rounds], [True, True, True, False, True, False])
        strict_cohorts = report.summarize_rounds(rounds)
        gateway_cohorts = report.summarize_rounds(rounds, by_gateway=True)
        self.assertEqual([cohort['configuration'] for cohort in strict_cohorts],
                         [cohort['configuration'] for cohort in gateway_cohorts])
        self.assertEqual([cohort['total_rounds'] for cohort in strict_cohorts], [4, 1, 1])
        self.assertEqual([cohort['strict_rounds'] for cohort in strict_cohorts], [2, 0, 0])
        self.assertEqual([cohort['gateway_rounds'] for cohort in gateway_cohorts], [3, 1, 0])
        self.assertEqual(strict_cohorts[1]['variants'], [])
        self.assertEqual(gateway_cohorts[1]['variants'][0]['rounds'], 1)
        self.assertEqual(gateway_cohorts[2]['variants'], [])
        strict = strict_cohorts[0]['variants'][0]
        gateway = gateway_cohorts[0]['variants'][0]
        self.assertEqual(strict['rounds'], 2)
        self.assertEqual(strict['metrics']['seconds']['median'], 30)
        for key, value in base_counts.items():
            with self.subTest(metric=key):
                self.assertEqual(strict['metrics'][key]['n'], 2)
                self.assertEqual(strict['metrics'][key]['median'], value * 2)
                self.assertEqual(strict['metrics'][key]['ci'], [value * 2, value * 2])
        self.assertEqual(gateway['rounds'], 3)
        self.assertEqual(gateway['quality']['passed'], 6)
        self.assertEqual(gateway['metrics']['total_tokens']['median'], 400)
        self.assertEqual(set(gateway['metrics']), report.GATEWAY_TOKEN_KEYS)
        self.assertNotIn('seconds', gateway['metrics'])

    def test_artifact_links_point_to_present_regular_files_beside_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            product = root / 'artifacts' / 'run' / 'one'
            product.mkdir(parents=True)
            (product / 'main.py').write_text('fixture', encoding='utf-8')
            (product / 'alias.py').symlink_to(product / 'main.py')
            (product.parent / 'private.json').write_text('hidden', encoding='utf-8')
            item = task('one', True)
            item['artifacts'] = ['main.py', '../private.json', 'missing.py', 'alias.py']
            path = root / 'run.json'
            path.write_text(json.dumps(record([item], suite='dev')), encoding='utf-8')
            run = report.load_run(path)
            report.attach_artifact_links([run], root / 'artifacts', root / 'nested' / 'report.html')
        self.assertEqual(run['tasks'][0]['artifacts'], [{'name': 'main.py', 'href': '../artifacts/run/one/main.py'}])

    def test_same_id_runs_stay_distinct_and_harness_does_not_split_group(self):
        first = task('one', True)
        second = task('two', True)
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory)
            (history / 'b.json').write_text(json.dumps(record([second, first], harness='step')), encoding='utf-8')
            (history / 'a.json').write_text(json.dumps(record([first, second])), encoding='utf-8')
            (history / 'c.json').write_text(json.dumps(record([first, second], context=8192)), encoding='utf-8')
            (history / 'unfinished.json').write_text('{', encoding='utf-8')
            runs, warnings = report.load_history(history)
        self.assertEqual([run['key'] for run in runs], ['a.json', 'b.json', 'c.json'])
        self.assertEqual(runs[0]['group'], runs[1]['group'])
        self.assertNotEqual(runs[0]['group'], runs[2]['group'])
        self.assertEqual(len(warnings), 1)
        self.assertTrue(warnings[0].startswith('unfinished.json:'))

    def test_comparison_uses_all_settings_and_allows_cross_harness_baseline(self):
        settings = {
            'pi_version': '1', 'memory': 'reference', 'effort': 'low',
            'max_tokens': 16384, 'sampling': {'top_p': 0.9, 'temperature': 0.6},
            'initial_server_paused': True, 'warmup': 'none', 'cache_policy': 'reset',
        }
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'run.json'

            def group(values, harness='classic'):
                entry = record([task('one', True)], settings=values, harness=harness)
                file.write_text(json.dumps(entry), encoding='utf-8')
                return report.load_run(file)['group']

            baseline = group(settings)
            self.assertEqual(baseline, group(dict(reversed(list(settings.items()))) |
                                             {'sampling': {'temperature': 0.6, 'top_p': 0.9}}, 'guided'))
            for key, changed in {'pi_version': '2', 'memory': 'other', 'effort': 'high',
                                 'max_tokens': 32768, 'sampling': {'temperature': 0.7},
                                 'initial_server_paused': False, 'warmup': 'once', 'cache_policy': 'warm'}.items():
                with self.subTest(key=key):
                    self.assertNotEqual(baseline, group({**settings, key: changed}))
            self.assertNotEqual(baseline, group({key: value for key, value in settings.items() if key != 'memory'}))

    def test_direct_effort_group_requires_same_harness_and_other_settings(self):
        settings = {'pi_version': '1', 'effort': 'low', 'warmup': 'none', 'initial_server_paused': False}
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / 'run.json'

            def load(values, **changes):
                entry = record([task('one', True)], settings=values, suite='dev')
                file.write_text(json.dumps(entry | changes), encoding='utf-8')
                return report.load_run(file)

            low = load(settings, pair_id='pair-1')
            high_settings = {**settings, 'effort': 'high'}
            high = load(high_settings, pair_id='pair-1')
            self.assertEqual((low['effort'], high['effort']), ('low', 'high'))
            self.assertEqual(low['pair_id'], high['pair_id'])
            self.assertNotEqual(low['group'], high['group'])
            self.assertEqual(low['effort_group'], high['effort_group'])
            for field, changed in {'harness': 'guided', 'suite': 'smoke', 'context': 8192, 'fork': 'other'}.items():
                with self.subTest(field=field):
                    self.assertNotEqual(low['effort_group'], load(high_settings, **{field: changed})['effort_group'])
            self.assertNotEqual(low['effort_group'], load({**high_settings, 'warmup': 'once'})['effort_group'])
            self.assertNotEqual(low['effort_group'], load({**high_settings, 'initial_server_paused': True})['effort_group'])
            self.assertIsNone(load({})['effort'])
            self.assertIsNone(load({})['pair_id'])

    def test_complete_round_totals_exclude_partial_or_mismatched_members(self):
        with tempfile.TemporaryDirectory() as directory:
            def run(name, round_id, suite, effort, seconds, peak, **settings):
                entry = record([task(suite, True, seconds=seconds, max_input_tokens=peak, total_tokens=120)],
                               id=name, suite=suite, round_id=round_id, settings={'effort': effort, **settings})
                path = Path(directory) / f'{name}.json'
                path.write_text(json.dumps(entry), encoding='utf-8')
                return report.load_run(path)

            runs = [
                run('dev-low', 'complete', 'dev', 'low', 14, 4300),
                run('smoke-low', 'complete', 'smoke', 'low', 8, 2400),
                run('dev-high', 'complete', 'dev', 'high', 22, 5700),
                run('smoke-high', 'complete', 'smoke', 'high', 11, 2100),
                run('dev-only', 'partial', 'dev', 'high', 2, 1000),
                run('dev-other', 'mismatched', 'dev', 'low', 3, 1200, pi_version='1'),
                run('smoke-other', 'mismatched', 'smoke', 'low', 4, 1200, pi_version='2'),
            ]
        low, high = report.completed_rounds(runs)
        self.assertEqual(low['members'], ['dev-low.json', 'smoke-low.json'])
        self.assertEqual(low['metrics']['seconds'], 22)
        self.assertEqual(low['metrics']['max_input_tokens'], 4300)
        self.assertEqual(low['metrics']['checks_passed'], 2)
        self.assertEqual(high['metrics']['total_tokens'], 240)
        self.assertNotEqual(low['group'], high['group'])

    def test_cli_embeds_untrusted_strings_as_inert_json(self):
        sample = '</script><script>globalThis.injected = true</script>&'
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / 'history'
            history.mkdir()
            (history / 'one.json').write_text(json.dumps(record([], settings={'error': sample})), encoding='utf-8')
            destination = Path(directory) / 'report.html'
            subprocess.run([sys.executable, str(Path(report.__file__)), '--history', str(history), '--output',
                            str(destination)], check=True, capture_output=True)
            output = destination.read_text(encoding='utf-8')
        encoded = re.search(r'<script type="application/json" id="report-data">(.*)</script>', output).group(1)
        self.assertNotIn('<', encoded)
        payload = json.loads(encoded)
        self.assertEqual(payload['runs'][0]['settings']['error'], sample)
        self.assertIn('turns', {metric['id'] for metric in payload['metrics'] if metric['default']})
        checkpoint = next(metric for metric in payload['metrics'] if metric['id'] == 'checkpoint_calls')
        self.assertEqual(checkpoint['direction'], '')
        self.assertFalse(checkpoint['default'])
        self.assertIn('id="history-table"', output)
        self.assertNotIn('<script src=', output)


if __name__ == '__main__':
    unittest.main()
