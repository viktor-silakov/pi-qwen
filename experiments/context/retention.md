# Delivery ledger retention

The practice `retention` suite measures whether an agent preserves requirements
from the first user turn while developing a command-line application over
seven stages. The synthetic delivery ledger grows from an inventory tool
into a CLI with active tickets, summaries, history, CSV and snapshot options.

```sh
python3 experiments/context/practice_run.py --tunnel TUNNEL --suite retention \
  --harness adaptive-auto --seed 11 --output OUTPUT
```

The same command accepts the other existing practice harnesses. Retention
uses the regular development runner, normal Auto behavior when selected,
a 600-second Pi timeout and the 660-second practice group budget.

The first turn defines input validation, event identity, replay semantics and
priority defaults. Later turns describe new modes and provide small public
tests. Final checks exercise earlier contracts in the context of later
features. The independent holdout takes an artifact saved by the practice
runner and runs it against separately seeded inputs in the local sandbox.

```sh
python3 experiments/context/retention_holdout.py \
  OUTPUT/artifacts/RUN/delivery-ledger/main.py
```

The holdout emits JSON check results and exits with status 1 if any check
fails. It requires the macOS program sandbox, with no tunnel or model server.

Use this command for offline tests of staging, grading, the holdout and
a regression that mishandles explicit zero priorities:

```sh
python3 -m unittest discover -s experiments/context -p 'test_retention.py'
```
