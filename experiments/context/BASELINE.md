# Classic harness baseline

Two runs on 2026-12-16 passed all four tasks and all 33 checks each. Across both runs, eight task attempts passed 66 check executions in 148.602 seconds of Pi process time. The gateway was configured for 1,048,576 context tokens.

- **A** · 06:56:32 UTC · `20261216T065632Z-7695a4e1`
- **B** · 06:57:54 UTC · `20261216T065754Z-22238ab4`

| Metric | A | B | Combined |
| --- | ---: | ---: | ---: |
| Tasks passed | 4/4 | 4/4 | 8/8 |
| Checks passed | 33/33 | 33/33 | 66/66 |
| Pi process time, s | 78.387 | 70.215 | 148.602 |
| Uncached input tokens | 8,861 | 9,427 | 18,288 |
| Cache-read tokens | 10,752 | 15,136 | 25,888 |
| Cache-write tokens | 0 | 0 | 0 |
| Output tokens | 8,917 | 8,192 | 17,109 |
| Total tokens | 28,530 | 32,755 | 61,285 |
| Cache-read share of input | 54.82% | 61.62% | 58.60% |
| Model turns | 11 | 11 | 22 |
| Tool calls | 10 | 10 | 20 |

| Task ID | Version | Checks per run | A time, s | B time, s | A tokens | B tokens |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `ledger-report` | `1` | 7/7 | 17.708 | 8.433 | 7,384 | 5,504 |
| `merge-windows` | `1` | 8/8 | 10.470 | 8.586 | 5,428 | 3,286 |
| `resolve-env` | `1` | 10/10 | 25.119 | 13.479 | 6,338 | 4,302 |
| `route-events` | `1` | 8/8 | 25.090 | 39.717 | 9,380 | 19,663 |

The observed tool calls were 9 reads and 11 writes across both runs. All reads came from `route-events`. Both runs recorded zero tool errors, execution errors, refusals, and Pi or program timeouts.

## Settings and audit

Both runs used `classic`, model `qwen4:35b-a3b-nvfp4`, server variant `local/qwen4`, a `26G` memory budget, low effort, a 16,384-token output cap, and server-default sampling. Pi started a fresh session per task with session persistence and extension discovery disabled. Both runs started with the server already unpaused, without an explicit warmup or cache reset. Timeouts were 600 seconds per Pi process and 4 seconds per program invocation.

Pi reported CLI version `0.84.2` in both runs. The repository setup documents package version `1.10.0`. The relationship between those version strings was outside this audit. Record and match the observed CLI version in follow-up runs.

The audit matched every result's task version and ordered check names to the 33 check definitions in [tasks.py](tasks.py). It verified each task's total as uncached input + output + cache read + cache write and matched each tool count to its per-tool breakdown. The cache-read share divides cache-read tokens by uncached input + cache read + cache write. The frozen task source has SHA-256 `806d73cf0e10409bb6e4ffcec65812c10f6bc1e45c2228028a718f23f96a3d2b`. The result files identify tasks by version and contain no source checksum.

## Interpreting a follow-up

Time includes model and tool activity inside Pi and excludes verification and gateway preflight. Token counts sum across model turns, including repeated input. Actual input totaled 19,613 tokens in A and 24,563 in B across all turns. These small tasks exercise a gateway configured for 1M and leave near-limit behavior unmeasured. Refusals use a heuristic based on final assistant text.

The two runs averaged 74.301 seconds and 30,642.5 total tokens per run. B finished faster despite using more total tokens, and `route-events` drove the increase. For a state-harness comparison, match task source and settings, check quality first, and examine `route-events` alongside suite totals. Track actual `step_state` calls and cache-read share. Two consecutive runs describe the observed variation, with additional repeats needed to estimate a stable harness effect.
