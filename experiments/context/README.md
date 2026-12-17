# Pi context benchmark

Compare `adaptive-auto`, `classic`, `state`, `guided`, `working`, `working-v2`, and `adaptive` on the
same Qwen model (`qwen4:35b-a3b-nvfp4`, served as `local/qwen4`), task versions,
and inference settings.

## Suites

- `--suite dev` (default) builds three runnable Python CLIs. Duplicate Files
  inventories repeated file contents in a sample directory. Playwright Failures
  summarizes unexpected test results from a JSON reporter export. Access
  Triage repairs an existing log parser, adds filters, and produces a redacted
  route report in three stages. See [the development baseline](DEV_BASELINE.md).
- `--suite smoke` repeats the original four compact tasks with restricted
  file tools. See [the frozen classic baseline](BASELINE.md).
- `--suite all` runs both suites in each round.

Development tasks use Pi's read, write, edit, and Bash tools in an offline
workspace. The task asks Pi to run the sample CLI and visible acceptance
tests as separate Bash commands. The verifier reruns the visible cases and
additional hidden cases against the final CLI. The access-log task checks
each stage during development and all stages in the final verification.

## Run

On the inference Mac, follow the [LAN setup guide](../../docs/lan.md) to install
the pinned Pi client and start the Qwen gateway. The benchmark expects the
initialized `pi-qwen4-remote` wrapper on `PATH`, macOS `sandbox-exec`, the
existing server token, and the loopback gateway on port 8787 with a
1,048,576-token context. Keep the model, memory budget, and server defaults
fixed while comparing harnesses.

Run from this directory on a machine with Python 3.9+ and a working VS Term
connection. Substitute your tunnel name for `devbox`.

```sh
python3 run.py --tunnel devbox --suite dev --repeat 2
python3 run.py --tunnel devbox --suite dev --harness classic --repeat 2
python3 run.py --tunnel devbox --suite dev --harness state --repeat 2
python3 run.py --tunnel devbox --suite dev --harness guided --repeat 2
```

To measure run-to-run drift across all seven tasks, run three rounds with
the same effort. With no harness selected, development uses `adaptive-auto`
and smoke uses `classic`. In an `all` run, an explicit `adaptive-auto` also
uses Classic for the smoke half. Select `--harness classic` to use Classic
in both suites. The legacy development flag `--auto-check` with no harness
selected uses Classic with readiness checks and saves the profile as `auto`.

```sh
python3 run.py --tunnel devbox --suite all --harness classic --effort low --repeat 3
```

Each round runs `dev` then `smoke` on the inference Mac. The two history
entries share a `round_id`, so the six entries from this command form three
rounds.

Effort defaults to `low`. Use `--effort high` for high-effort runs or compare
both settings under the same harness with a balanced pair order.

```sh
python3 run.py --tunnel devbox --suite dev --harness classic --effort both --repeat 2
```

With `--effort both`, each repeat is a pair. The first pair runs low then
high and the second runs high then low. Each pair shares a `pair_id` in
history, and each result records its own `settings.effort`. With `--suite all`,
a round contains both suites at both effort levels, and each suite has its
own `pair_id` within the shared `round_id`.

Each completed measurement is saved under `history/` and refreshes
`report.html`. Open the HTML locally, or rebuild it from saved data with
`python3 report.py --history history --output report.html`. Development runs
save runnable bundles under `artifacts/<run-id>/<task-id>/` with the generated
`main.py`, the sample data, and `test_acceptance.py`. From a bundle directory,
run `python3 -m unittest -v` to replay the visible checks. The state harness
stages the checkpoint extension from the repository root. A run with zero
model responses is retained in the repository's `.state/failed/` for diagnosis
and excluded from reported comparisons.

`guided` loads the same checkpoint extension and adds a system instruction to
call `step_state` once, alone, before the first write if the agent reads at
least three distinct files. The instruction asks the agent to capture observed
requirements, tests, and critical facts, and to reread only for missing
information. Task prompts and tool permissions are shared with `state`.
For interactive use, load both extensions from the repository root.

```sh
pi-qwen4 -- -e "$PWD/step-state.ts" -e "$PWD/experiments/context/guided.ts"
```

`working` is an optional profile for separate user-triggered steps with
completed tool batches. It summarizes prior steps with tool evidence and
short assistant handoffs. User requests, the current turn, and the stored
transcript stay intact.

```sh
python3 run.py --tunnel "$TUNNEL" --suite dev --harness working
```

Set `TUNNEL` to your VS Term tunnel name before running the command. Compare
with `--harness classic` as the control. Lower context cost on long
phases is a hypothesis. Changed cache prefixes may increase uncached input
tokens.

## Interactive acceptance

Load the Adaptive and Auto extensions together from the project root.

```sh
pi -e ./adaptive-context.ts -e ./interactive-auto.ts
```

End a request with a separate line such as `Auto: npm test` or
`Auto: python3 -m unittest`. For another trusted shell command, set
`PI_QWEN_ACCEPT` for the first request only. Use a command that verifies
the whole outcome. Tests run with the same access as Pi's Bash tool.
Only use this in a trusted workspace.

After a successful write or edit the model can call `verify_task` alone.
A successful check ends that request and keeps the session open. A failure,
recognizable empty test run or queued work prevents early completion.
Without a criterion Pi finishes normally. The interactive check relies on
the user command. Benchmark Auto uses a separate verifier and recorded
product checks. Both include the time spent checking during the task.

## Repeated measurements

Use the [selection protocol](PROTOCOL.md) before deciding whether to keep a
change. The [research notes](RESEARCH.md) link each proposed strategy to
its motivation. Keep raw snapshots, generated programs and reports local.

```sh
python3 series.py --tunnel devbox --harness classic --effort both --clean 5 --attempts 12
python3 ab.py --tunnel devbox --a classic --b state --effort low --rounds 2 --attempts 4 --until "$(($(date +%s) + 3600))"
```

Both commands run sequentially. The deadline stops scheduling new suites.
An active suite can finish after that time. The A/B command alternates order,
keeps raw evidence for rejected attempts, and writes its own summary under
the ignored project state directory. To score an existing collection, use
`compare.py --history history --artifacts artifacts --effort low --a`
followed by the control round IDs, `--b` and candidate IDs. Supply a later
disjoint confirmation block with `--repeat-b`. The comparator verifies tool
checks and reruns [independent fixtures](holdout.py) against the chosen
programs. It identifies legacy bundles without a stored digest. A decision
never changes the installed harness automatically.

The [endurance exercise](endurance.md) uses its own workload and history.
Self-run stage tests indicate test activity. The external verifier checks
the delivered behavior. A reported phase pass by itself is insufficient.

## Host load

Suites and tasks run sequentially. An exclusive lock on the inference host
rejects overlapping suites launched by the same OS user. The lock is released
when the benchmark process exits. Other clients of the model server and
unrelated applications can still compete for resources.

Each new task records sampled host CPU and GPU utilization, one-minute load
average, memory pressure, and swap usage during Pi execution. These are
host-wide readings. Peaks are sampled maxima. Swap growth measures the maximum
increase above the initial amount in use. A high swap level alone does not
establish that paging slowed a task. Missing counters remain unknown.
The report omits the host section for historical runs without samples.
Process names and command lines are excluded from benchmark records.

Where the local gateway log is available, each task also counts successful
completion response starts during the timed interval. More responses than
model turns can indicate other requests or retries. This count cannot identify
a client or measure time spent waiting in the queue. A request that already
started streaming before the task began is outside this count.

## Read the results

- Compare task pass rate and individual checks for the same suite and task
  versions first. Each repeat uses the same task inputs, and each task starts
  a fresh Pi session.
- Duration measures Pi process wall-clock time, including response generation
  and tool work. It excludes program verification and gateway preflight.
  Compare timings across repeated runs and check the starting pause state.
  The benchmark uses the gateway's default cache policy, including any
  existing cache entries. Wake-up time can affect early tasks.
- Refusal counts are a heuristic based on the opening words of the final
  assistant text. Check failure and model or tool errors are measured separately.
- The 1M number is the configured context limit. Actual input consists of the
  task prompt and tool history, which occupy a small fraction of that window.
  Compare observed token use, cache activity and
  `step_state` calls to see how much replay the harness actually avoided.
  A state or guided run can finish without taking a checkpoint.

Run the local suite with `python3 -m unittest discover -s . -v`.

## Stable prefix and large inputs

The `working-v2` extension leaves the first completed phase intact if its
messages after the first user request fit in 64 KiB of serialized UTF-8.
An oversized trace uses the same validation and summary as `working`.
The initial user request does not count against this budget. Subsequent
completed phases are summarized independently, so an edit reminder stays
with its original phase. The live phase and the stored session stay intact.
The byte budget controls projection, not the model's token window.

Use the same seed and effort for every profile. Start with a warm, idle
gateway. Before each run, check three consecutive host samples. Set the
memory argument to the configured gateway budget. This probe never changes it.

```sh
python3 quiet.py --tunnel devbox --memory 24G --timeout 90 &&
  python3 endurance_run.py --tunnel devbox --harness working-v2 --seed 3 --effort low
```

Compare with `classic` and `working` in the [endurance workload](endurance.md).
The [browser workload](browser_workload.md) uses source from this checkout
to exercise 100,000–300,000 input tokens. Keep the tree unchanged while
collecting a comparison. The report uses the workload hash to separate
different inputs. Use the first measured input to check the target.
Inspect uncached input, cache reads, output and acceptance separately.
Treat preflight as a scheduling aid. A busy interval during the run still
excludes it from clean timing comparisons.

Use the [practice benchmarks](practice.md) for seeded maintenance, long
development and Chromium feedback runs with Classic, Adaptive or Auto.
