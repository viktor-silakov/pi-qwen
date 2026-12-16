# Browser report workload

Three cumulative turns ask the model to add a measurement status facet, add a
reset interaction, and make run and task navigation shareable. The task edits
the same standalone HTML template that `report.py` uses to build the report.
The first turn includes complete source and test references from this repo.
The input token count depends on the tokenizer and should be taken from the
gateway's first measured request.

`browser_workload.task_source(seed)` produces an importable `dev_tasks.py`
with the task `browser-report`. Keep the same generated file and seed across
paired arms. The measurement sandbox only lets the model write `main.py`.
The program emits a JSON array of unique [find, replacement] edits and the
remote check runs it once with an empty argument list and stdin. On success,
the harness captures stdout in `browser-patches.json`. That check confirms
that the patch applies to the report template. Feature scoring comes from
the separate Chromium checks.

Use Python 3, Playwright 1.48+ and local Chromium. Prior to validating, install
the dependency and browser in an isolated Python environment.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install 'playwright>=1.48,<2'
.venv/bin/python -m playwright install chromium
```

If a compatible Chrome for Testing is already installed, set `PI_QWEN_CHROMIUM`
to its executable path. Run the verifier on the directory that contains the
captured `browser-patches.json`.

```sh
.venv/bin/python -c 'from pathlib import Path; from experiments.context.browser_workload import verify; import json, sys; print(json.dumps(verify(Path(sys.argv[1]), int(sys.argv[2])), ensure_ascii=False, indent=2))' ARTIFACT_DIRECTORY SEED
```

The verifier renders seed-specific synthetic run records with the trusted
report generator and applies the data-only patch. It serves each HTML
document from memory in a fresh sandboxed headless Chromium context at
`https://report.invalid/`. Request interception and the document's
Content Security Policy block external resources and connections. No
user Chrome profile, generated Python, local web server, or benchmark
history artifacts are needed for this step.

Run the verifier's regression tests with Chromium enabled.

```sh
PI_QWEN_BROWSER_SMOKE=1 .venv/bin/python -m unittest experiments.context.test_browser_workload
```

## Run a measurement

From the checkout root, use the same Python environment for the runner and
Playwright. Change only the harness across arms of the same seed.

```sh
.venv/bin/python experiments/context/browser_run.py --tunnel devbox --seed 0 --effort low --harness classic
```

Repeat with `working-v2` and `working`. Open `.state/browser/report.html`
for comparisons. Results with no input are kept separately in
`.state/browser/failed`. A nonzero exit can mean a failed feature check or
a first input outside 100,000–300,000 tokens. Read the stored measurement
before retrying. The elapsed model time excludes browser verification.

Version 2 spells out the existing browser check for returning to the initial
URL without a fragment. The browser assertions are unchanged. Keep version 1
results separate, since that instruction was implicit in the first prompt set.
