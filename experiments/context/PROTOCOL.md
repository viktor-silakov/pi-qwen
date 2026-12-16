# Context experiment protocol

## Collection

Use one model, one server, a 1,048,576-token limit, the same Pi release, and
the same task versions. Run tasks serially. Warm the model before starting.
Alternate low/high order and collect five eligible rounds per effort. Each
round includes three development tasks and four smoke tasks. Development has
Bash and smoke keeps its original restricted tool set.

The host preflight samples the server before each suite and waits up to 15 s
when CPU exceeds 80%, GPU exceeds 50%, or macOS memory pressure exceeds normal.
The initial strict cohort requires a ready, warm server, normal memory pressure
throughout, positive model turns, no transport errors or timeouts, and one
successful gateway completion per model turn on each task. These conditions
cannot rule out all external work. Failed acceptance checks, tool errors and
refusals remain in the denominator. Keep excluded attempts in local history.
Do not use pre-instrumentation runs as verified controls.

## Decision rule

Select by useful work first. Require at least the control's pooled task and
check pass rates and no loss of coverage on the long task. Verify candidate
products on independent held-out inputs. A lower token count caused by
skipping implementation or tests does not count. Report the number of calls,
test executions, peak model input, errors and refusals. Recheck results on a
fresh repeat before retaining a candidate.

For an exploratory win require at least 5% fewer median total API tokens
without more than 10% slower median runtime, or at least 10% faster median
runtime with no increase in median tokens. Use the same effort for both sides.
Compare medians, sample standard deviation and coefficient of variation.
The Student interval in the report describes uncertainty in the mean. Small
samples and sequential comparisons are exploratory. Compare to the current
best as well as the frozen classic control. Stop after an hour without an
accepted improvement during optimization or at the overall four-hour limit.
Keep classic available. Revert unsuccessful implementations and preserve
their scores and rejection reasons separately.

## Interpretation

Input size includes cached tokens. The sum of minima of adjacent input sizes
is an upper bound on adjacent prefix reuse by length, not an identification
of repeated content. Growth sums only positive changes. Exact duplicates
compare complete tool text blocks using temporary fingerprints. The stored
results contain only sizes and counts. Read counts refer to an explicit
read tool on the same normalized path. Two different slices can differ.
Cached input can be cheaper than generating a replacement summary, so also
compare uncached input, output, cache reads, and elapsed time.

## Secondary comparison

When host pressure prevents a full timing series, also report a separate
analysis of token counts and acceptance tests for warm runs with complete
gateway accounting, no model errors and no timeouts. Never use these data
to claim a speedup or to fill a missing clean timing round. Agreement of
counts cannot establish which client issued each request. This secondary
analysis was added after eight complete rounds with zero clean timing pairs.

## Exploratory interpretation added after the first two long pairs

The six-phase CLI exercise has its own report. Pair the same fixture seed
and inference settings. Recheck the delivered products on a seed outside
the measurement set. Report the total input, uncached input, cache reads,
output, maximum input and acceptance separately. A sustained reduction in
token volume on the long exercise can justify preserving an opt-in research
profile for replication. It cannot promote that profile as the default or
override a failed seven-task comparison. Estimates from host-contended runs
do not justify a timing claim.
