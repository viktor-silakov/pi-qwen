# Classic development baseline

The development suite builds three offline Python CLIs with Pi's read, write,
edit, and Bash tools. Each task starts a fresh, non-persistent Pi session.
Access Triage receives three successive prompts in the same session, covering
parser repair, filters, and the redacted route report. Both runs use the
`classic` harness.

- **A** · 2026-12-16 07:16:07 UTC · `20261216T071607Z-14bb8d0d`
- **B** · 2026-12-16 07:18:17 UTC · `20261216T071817Z-87af02b2`

## Observed results

Both runs passed three tasks and all 29 independent checks. The per-task
results below use version `1` throughout. Bash counts show successes/attempts.

| Run | Task ID | Checks | Time, s | Turns | Total tokens | Cache read | Peak input | Bash |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | `duplicate-files` | 8/8 | 20.064 | 6 | 14,934 | 10,880 | 2,998 | 3/3 |
| A | `playwright-failures` | 9/9 | 18.707 | 7 | 21,870 | 18,176 | 4,105 | 4/4 |
| A | `access-triage` | 12/12 | 74.917 | 21 | 120,330 | 108,160 | 8,907 | 6/7 |
| A | **Suite** | **29/29** | **113.688** | **34** | **157,134** | **137,216** | **8,907** | **13/14** |
| B | `duplicate-files` | 8/8 | 9.746 | 8 | 21,041 | 18,048 | 3,331 | 4/4 |
| B | `playwright-failures` | 9/9 | 23.978 | 7 | 21,977 | 17,952 | 4,104 | 3/3 |
| B | `access-triage` | 12/12 | 37.301 | 16 | 79,288 | 70,368 | 7,076 | 6/6 |
| B | **Suite** | **29/29** | **71.025** | **31** | **122,306** | **106,368** | **7,076** | **13/13** |

Cache writes were zero. A recorded 13,251 uncached input tokens and 6,667
output tokens. B recorded 10,938 uncached input tokens and 5,000 output
tokens. All token totals reconcile. A recorded three tool errors on Access
Triage, including one failed Bash call in that task. B recorded zero tool
errors. Both runs recorded zero refusals, execution errors, and timeouts.

## Test evidence and coverage

| Access Triage stage | A | B |
| --- | --- | --- |
| Parser repair and summary | Pass | Pass |
| Combined filters | Pass | Pass |
| Redacted route report | Pass | Pass |

Under A's test classifier, Duplicate Files had no recognized test success,
Playwright Failures had one, and Access Triage had four. A did not record
recognized invocation counts. Under B's classifier, those tasks recorded
1/1, 1/1, and 5/5 successful recognized unittest invocations, respectively.
An invocation can run multiple test methods.

Independent final scoring covered 10 visible and 19 hidden cases per run.
Duplicate Files had 2 visible and 6 hidden checks, covering nested paths,
size thresholds, and invalid roots. Playwright Failures had 2 visible and
7 hidden checks, covering nested reporter data, project outcomes, error
messages, and malformed input. Access Triage had 6 visible and 6 hidden
checks, covering malformed records, filters, route redaction, and p95.

## Model and settings

The gateway served Qwen `qwen4:35b-a3b-nvfp4` as `local/qwen4`, with a
1,048,576-token configured context and 26G memory budget. Pi reported CLI
version `0.84.2`. Both runs used low effort, a 16,384-token output limit,
server-default sampling, no session persistence, and disabled extension
discovery. The server was already unpaused at the start of both runs. There
was no explicit warmup or cache reset. Pi had 600 seconds per task and the
independent verifier had four seconds per program invocation.

## Measurement

- Time is Pi process wall-clock time, including model generation and tool work.
  It excludes verifier subprocesses and gateway preflight.
- Total tokens sum uncached input, output, cache reads, and cache writes over
  model turns. Peak input is the largest single-turn sum of uncached and
  cached input. The observed maximum was 8,907 tokens. These runs leave
  near-limit performance unmeasured.
- Bash attempts count recorded Bash calls. Success means a zero command exit
  status under the same rule in both runs. The test-recognition rule broadened
  between runs. A recognized only standalone unittest commands. B recognizes
  qualified or chained unittest invocations and checks for an actual unittest
  summary and outcome. Compare Bash attempts and command success across runs.
  Treat recognized test successes as per-run evidence under the corresponding
  classifier.
- A stage result records the last recognized Bash test outcome in that phase.
  Independent final verification exercises the final program and scores both
  the visible acceptance cases and additional hidden cases.

The audit matched every check name and task version to the frozen
[development task definitions](dev_tasks.py). Their SHA-256 is
`779dac9b6408958d659749e7c5d9ece96c9ab2eecefc114890c9657b77dfc978`.

Access Triage accounted for most of the observed time and token difference
between runs. Keep task versions fixed and include its stage outcomes alongside
suite totals when comparing another harness. These two classic observations
establish the measured range for this suite under the recorded settings.
