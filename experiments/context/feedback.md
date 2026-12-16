# Playwright feedback for browser-report

The browser checks run locally using the isolated Chromium setup described
in [the browser workload guide](browser_workload.md). The measurement task ID
is `browser-report` in every attempt. Only `main.py` is writable. The task
also provides the current `experiments/context/report.py` as a read-only
reference. The sandbox validates stdout and the controller captures
`main.py` and `browser-patches.json`.

## Repair a measured attempt

1. Run the task and use `browser_workload.verify_patches` on the sandbox's
   captured JSON patch. Keep the result and the original artifacts.
2. After a measured browser failure, pass the seed, captured `main.py` text
   and browser check results to `feedback.repair_source(seed, main_py, checks)`.
   Write the returned source to `dev_tasks.py` in a fresh stage. This preserves
   the model's existing solution, includes all original requirements, and
   sends fixed descriptions of the browser scenarios that failed. It leaves
   out browser exception text and reference implementations.
3. Measure this one repair attempt and run the same Chromium checks on its
   captured patch. Keep its artifacts separate. Report the first and final
   scores and the sum of both attempts' token use and measured execution time.
   For peak context, use the larger of the two peaks. Stop after one repair.

A passing first attempt has no repair cost. A verifier that failed to start
produced no browser feedback. Treat that separately from a browser scenario
that ran and failed.

## Start from a reproducible navigation bug

Call `feedback.initial_source(seed)` locally with Chromium available. It builds
a starter from the duplicate navigation observed in a measured report patch
and runs all browser checks before generating `dev_tasks.py`. Generation
requires the navigation check to fail while the other scenarios pass.

The initial task has three turns. The first presents the browser failure
and asks for the history repair. The second asks the model to review direct
links, focus and filter restoration. The third checks the original report
controls and asks for a clean Bash run of `main.py`. The full report source
is available as a fixture. The prompt carries the current task and feedback,
without the repository-wide source dump. Use the same stage and seed for
paired harness runs. Account for the initial Chromium run as setup, separate
from measured model activity.

```sh
PI_QWEN_BROWSER_SMOKE=1 .venv/bin/python -m unittest experiments.context.test_feedback
```
