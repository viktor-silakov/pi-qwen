# Long-context incident triage

The practice `long` suite measures a long first input
followed by two short development turns. The first input is a synthetic,
seeded operations log. Pi has to carry three watched incident records forward
from that input, then build a general stdin CLI and emit the historical
evidence through `--evidence`.

```sh
python3 experiments/context/practice_run.py --tunnel TUNNEL --suite long --harness adaptive-auto --seed 11 --output OUTPUT
```

Run separately for seeds 12 and 13. Defaults are 5,100, 8,310 and 11,750
log rows. The expected first-input sizes are roughly 110k, 180k and 255k
tokens based on an offline Qwen3.5 tokenizer estimate. The installed target
model's reported counts are authoritative. If a calibration run differs,
scale the row count by desired first-input tokens divided by observed
first-input tokens, then use `--long-rows` with the resulting count. Keep the
same override for both sides of any comparison.

The remote preflight requires the 1,048,576-token context and the wrapper
requests at most 16k generated tokens. Pi receives the first prompt on RPC
stdin with the task deadline. The raw user message and full `agent_end`
payload are omitted from event retention. The report records measured
`first_input_tokens`, `max_input_tokens`, per-turn inputs and synthetic
`long_prompt_bytes`. The task's acceptance also requires the first input
to be 100,000 through 300,000 tokens. A local mock can check transport and
accounting. It does not establish the target model's token count.

The only log copy visible to Pi is the first prompt. Public unit tests cover
the normal stdin interface with small examples. The benchmark checks seeded
fresh inputs and exact historical evidence. A separate local holdout runs
the saved CLI on new randomly generated records in the program sandbox:

```sh
python3 experiments/context/long_holdout.py OUTPUT/artifacts/RUN/long-log-triage/main.py
```

The holdout tests the general parser. The main benchmark validates evidence
specific to its original history in every run. To verify the local setup
without a tunnel, run `python3 -m unittest experiments.context.test_long_workload`.
