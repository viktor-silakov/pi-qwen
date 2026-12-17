# Practice benchmarks

`practice_run.py` stages each measurement in a fresh temporary directory. It
accepts the same VS Term tunnel explicitly for every profile. Run the command from the repository root.

```sh
python3 experiments/context/practice_run.py --tunnel TUNNEL --suite maintenance --harness classic --seed 0
python3 experiments/context/practice_run.py --tunnel TUNNEL --suite endurance --harness adaptive --seed 0
python3 experiments/context/practice_run.py --tunnel TUNNEL --suite feedback --harness auto --seed 0
```

- **Classic** keeps the standard context and final checks.
- **Adaptive** uses the measured projection in `adaptive-context.mjs`. It
  compresses eligible completed phases through the existing working-context projection.
  The active phase and user prompts stay in context. It registers only a context
  hook and uses the normal benchmark tools.
- **Auto** runs Classic with explicit readiness checking. After a successful
  Bash call in the last phase, the harness can stop before another generation
  if the candidate passes hidden checks. A browser report also needs a
  digest-matched verdict from all seven local Chromium checks. The regular
  checks run again and the saved browser artifact is checked independently.
  Source checks appear once in maintenance results.
- **Adaptive Auto** (`adaptive-auto`) is the default practice profile. It combines
  Adaptive context projection with Auto readiness checks on maintenance, feedback
  and endurance. Select `--harness classic` to measure Classic.

```sh
python3 experiments/context/practice_run.py --tunnel TUNNEL --suite feedback --harness adaptive-auto --seed 0
```

The group summary totals counters across attempts. `projection_calls` counts
context hook invocations and `projection_changes` counts invocations that
changed the context. `auto_checks` counts readiness checks and `auto_stops`
counts verified early stops.

Install local Playwright and Chromium before running `feedback`, using the
setup in [the browser workload guide](browser_workload.md). The suite runs the
starter bug through Chromium before starting the measurement. If the measured
attempt leaves a browser failure and has a verified submission artifact, it
can make one repair attempt using that same `main.py`. Its summary includes
cost from both attempts.

Each maintenance task gets 120 seconds of Pi time. An endurance or initial
feedback task gets 600 seconds. A feedback repair receives the available
portion of the 660-second group budget, less 15 seconds reserved for overhead.
A repair is skipped if that leaves under 30 seconds. The maintenance acceptance
budget is 300 seconds for the full group. Elapsed time includes staging, local
verification and saving results.

Summaries under `.state/practice/groups/` report functional pass separately
from budget and host quality. They record actual gateway memory per attempt,
and only report a stable shared memory value when all attempts agree. Clean
groups also require the expected context, an unpaused gateway, ready host
preflight, normal memory pressure and reconciled gateway completion counts.
Compare runs at matching memory settings. These rules do not by themselves
establish the performance benefit of a profile.

Run the local tests with Chromium enabled to exercise the browser bridge and
feedback path. This does not contact a VS Term tunnel.

```sh
PI_QWEN_BROWSER_SMOKE=1 python3 -m unittest discover -s experiments/context -p 'test_*.py'
node --test tests/*.test.mjs
```

## Quality and time to acceptance

The command updates `.state/practice/quality.html` after each group. A nonzero
exit includes a missed group deadline even when every functional check passed.
The report uses `adaptive-auto` as its baseline and includes Classic in the
comparisons. To use Classic as the baseline, regenerate the report.

```sh
python3 experiments/context/quality_report.py --baseline classic
```

Use matching task versions, model, memory, effort and initial workload hash.
Rotate the order of profiles across seeds. Count success within the deadline
first, then compare the full elapsed time per accepted task. Keep failures
and repair attempts in the cost. Use token counts to investigate changes.
Auto applies only to benchmark tasks that supply a trusted verifier. It
does not end regular interactive Pi sessions.

Use the [long-context incident triage](long_workload.md) exercise to measure
100k–300k first inputs with the separate `--suite long` option.

Use the [delivery-ledger retention exercise](retention.md) to check whether
early requirements survive later changes with `--suite retention`.
