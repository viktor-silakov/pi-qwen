# Phase 3 endurance validation

`rounds-audit` is an offline CLI development task based on the context
benchmark's JSON history format. The deliverable inventories a directory,
summarizes measurements by suite, effort, and harness, joins complete rounds,
computes signed high-minus-low deltas, records exclusions, and exports
spreadsheet-ready CSV. The data is generated for the exercise and fits in the
same restricted workspace as the existing development suite.

## Workload

The starter inventory crashes on a malformed file. Six successive prompts
repair and extend the same product in one Pi session.

| Phase | Change | Visible acceptance example |
| --- | --- | --- |
| 1 | Inventory and structural validation | Valid IDs and reasons for invalid files |
| 2 | Suite and effort summaries | Run, task, check, time, and token totals |
| 3 | Complete rounds | Two completed rounds and one missing suite |
| 4 | Matched effort deltas | Signed changes and percentages for dev and smoke |
| 5 | Measurement eligibility | No response, timeout, execution error, and contention |
| 6 | Legacy export and CSV delivery | Old smoke/low export with no checks |

There are six visible checks and ten additional final checks. The final
checks cover duplicate IDs, combined filters, empty CSV, incompatible and
duplicate round members, mismatched task versions, zero baselines, retained
group membership for exclusions, strict readiness, and missing input.
Scoring compares decoded JSON or CSV and accepts equivalent formatting and
small floating-point differences.

The deliverable is `main.py`. Sample files and visible tests are read-only
during development. The runnable artifact includes the example histories,
specifications, and `test_acceptance.py`. The independent reference
implementation remains in the local test file and is excluded from staging.

## Run the endurance suite

From the repository root, pass the inference Mac's VS Term tunnel name in
place of `devbox`.

```sh
python3 experiments/context/endurance_run.py --tunnel devbox --seed 0 --effort low --harness classic
python3 experiments/context/endurance_run.py --tunnel devbox --seed 0 --effort low --harness working
```

Each invocation performs one measurement. The default seed is 0, effort is
`low`, and harness is `classic`. Select another seed from 0 through 99,
effort `high`, or a harness from `state`, `guided`, and `working`. Compare
harnesses within the same seed before combining evidence.

The runner stages a private copy of the benchmark with the seeded workload
as its development suite. The existing development flow delivers the first
prompt and five followups in the same Pi session. On completion the local
staging copy is removed.

The repository's `.state/endurance/` contains the separate `history/` and
`report.html` for endurance. Runnable product bundles appear under
`artifacts/<run-id>/rounds-audit/`. Runs without model responses go under
`failed/`. From a retrieved bundle's task directory, run these commands to
replay the examples.

```sh
python3 main.py fixtures/base inventory
python3 main.py fixtures/base rounds
python3 main.py fixtures/base compare
python3 main.py fixtures/quality exclusions --require-ready
python3 main.py fixtures/legacy summary --format csv
python3 -m unittest -v
```

## Validation block

Budget 5–10 minutes for a complete six-phase run under the existing
600-second Pi limit. Allow extra time for preflight and verification.
A 30–60 minute block can fit six runs. For classic and two finalists, use two
seeds and reverse the harness order on the second seed. For classic and one
finalist, use three seeds and alternate which harness runs first. Keep model,
effort, host policy, and task version matched within each comparison.

Assess phase completion and final acceptance before comparing duration,
turns, input trajectory, repeated reads, or duplicate output. Preserve
timeout and contention status with the matching seed so exclusions remain
visible in the results.
