"""Build browser-report stages from real browser failures."""

import inspect
import json

if __package__:
    from . import browser_workload as workload
else:
    import browser_workload as workload


TASK_ID = "browser-report"
MAIN_LIMIT = 128 * 1024
FAILURE_STEPS = {
    "status_facet_before_period": (
        "Select the latest-ten period and a measurement status. The list, chart and detail "
        "must use the latest runs with that status. Change suite and effort to make the "
        "status unavailable and confirm that it falls back to all statuses."
    ),
    "reset_filters_preserves_selection": (
        "Set multiple history filters, choose an older visible run and switch to dark mode. "
        "Reset the filters and confirm that the selected run and theme are retained."
    ),
    "history_and_task_links": (
        "Open an older run, expand a task with spaces and special characters in its ID, "
        "and click its task link. The task should open and focus. Back should go to the "
        "run-only URL, then to the original unfragmented URL and original selection. "
        "Forward twice should reopen the run and task in order."
    ),
    "fragment_reveals_filtered_run": (
        "Open a history entry with an active suite filter, then navigate to a known "
        "run hidden by that filter. The first navigation should retain the filter. "
        "The second should reveal the target run and focus its heading."
    ),
    "direct_task_fragment": (
        "Load a fresh report with a fragment for a known run and task. The matching task "
        "should expand and its summary should receive focus."
    ),
    "unknown_fragment_keeps_default": (
        "Load a report with an unknown run fragment. The default run should stay usable."
    ),
    "empty_history": (
        "Load a report with an empty history. The empty state should be visible and the "
        "filters and detail panel should be hidden."
    ),
}


def _feedback(checks):
    failures = {check["name"] for check in checks
                if check.get("passed") is False and check.get("name") in FAILURE_STEPS}
    if not failures:
        raise ValueError("Expected at least one failing browser scenario.")
    # Browser errors can contain page-controlled text or private environment details.
    # Only the fixed scenario description crosses back into the model session.
    return "Playwright reported these failing scenarios:\n" + "\n".join(
        f"- {name}. {steps}" for name, steps in FAILURE_STEPS.items() if name in failures
    )


PATCH_CHECK = """import ast
import json
from pathlib import Path
import sys

tree = ast.parse(Path("experiments/context/report.py").read_text(encoding="utf-8"))
template = next(ast.literal_eval(node.value) for node in tree.body
                if isinstance(node, ast.Assign) and any(isinstance(target, ast.Name)
                and target.id == "PAGE" for target in node.targets))
pairs = json.load(sys.stdin)
for index, (find, replacement) in enumerate(pairs):
    if not find or template.count(find) != 1:
        raise SystemExit(f"Patch {index + 1} has no unique anchor")
    template = template.replace(find, replacement, 1)
print(f"{len(pairs)} patches applied. Browser checks pending.")
"""

GUIDE = (
    "Start with main.py, which contains all new event handlers. Use targeted searches "
    "for inspectRun, filteredRuns or a specific anchor if needed. Avoid reading the "
    "entire generator or importing it. Test patch application via Bash with "
    "'python3 main.py | python3 check_patch.py'. Chromium runs separately after "
    "submission. Keep each stage summary to two sentences."
)


def _source(seed, phase, main_py, prompt, followups=()):
    if not isinstance(main_py, str) or not main_py or len(main_py.encode("utf-8")) > MAIN_LIMIT:
        raise ValueError("Expected a nonempty main.py artifact within the measurement size limit.")
    task = {
        "prompt": prompt,
        "followups": followups,
        "version": f"feedback-{phase}.seed{seed}",
        "files": {
            workload.REPORT_PATH: (workload.SOURCE_ROOT / workload.REPORT_PATH).read_text(encoding="utf-8"),
            "main.py": main_py,
            "check_patch.py": PATCH_CHECK,
        },
        "artifacts": ("main.py", workload.PATCH_FILE),
        "writable": ("main.py",),
    }
    implementation = "\n\n".join(inspect.getsource(function) for function in
                                 (workload._validate_patches, workload._check_run))
    return (
        f"import json\n\nLIMIT = {workload.LIMIT}\nCHECK_NAME = {workload.CHECK_NAME!r}\n"
        f"TEMPLATE = {workload.report.PAGE!r}\n\n{implementation}\n\n"
        f"TASKS = {{{TASK_ID!r}: {task!r}}}\n"
        f"TASKS[{TASK_ID!r}]['check'] = lambda run: _check_run(run, TEMPLATE)\n"
    )


def repair_source(seed: int, main_py: str, checks: list[dict]) -> str:
    """Restore the measured attempt and ask for one repair using Playwright results."""
    feedback = _feedback(checks)
    first = workload.FIRST.split("\nRepository excerpts below")[0]
    prompt = (
        "Repair your previous implementation. It is already saved as main.py. The complete "
        f"original report source is available at {workload.REPORT_PATH}. Read the relevant sections and "
        "keep the features that already work. Make your changes in main.py and run "
        "'python3 main.py' via Bash before finishing this single repair stage.\n\n"
        "Original requirements for the complete task follow. They still apply.\n\n"
        f"{first}\n\n{workload.SECOND}\n\n{workload.THIRD}\n\n{feedback}\n{GUIDE}"
    )
    return _source(seed, "repair2", main_py, prompt)


def _seeded_patches():
    """Reproduce the duplicate History entries observed in the Classic patch."""
    return [
        ('id="history-count"', 'id="history-count" aria-live="polite"'),
        (
            '    <label class="field">Период',
            '''    <label class="field">Статус замера<select id="status-filter"></select></label>
    <button id="reset-filters" type="button">Сбросить фильтры</button>
    <label class="field">Период''',
        ),
        (
            "  const matching = forHarness.filter(run => !effortFilter.value || identify(run.effort) === effortFilter.value);",
            """  const forEffort = forHarness.filter(run => !effortFilter.value || identify(run.effort) === effortFilter.value);
  const status = byId('status-filter');
  const statusOptions = [...new Set(forEffort.map(run => run.status))];
  fillOptions(status, [['', 'Все статусы'], ...statusOptions.map(value => [value, statusLabel(value)])], status.value);
  const matching = forEffort.filter(run => !status.value || run.status === status.value);""",
        ),
        (
            "for (const id of ['suite', 'fork', 'harness', 'effort-filter', 'range'])",
            "for (const id of ['suite', 'fork', 'harness', 'effort-filter', 'status-filter', 'range'])",
        ),
        (
            "byId('run').addEventListener('change', render);",
            """function resetFilters() {
  for (const id of ['suite', 'fork', 'harness', 'effort-filter', 'status-filter']) byId(id).value = '';
  byId('range').value = '0';
  filteredRuns();
}

function writeFragment(runKey, taskId) {
  const params = new URLSearchParams({run: runKey});
  if (taskId) params.set('task', taskId);
  const fragment = '#' + params.toString();
  if (fragment !== location.hash) history.pushState(null, '', fragment);
}

function restoreFragment() {
  const fragment = new URLSearchParams(location.hash.slice(1));
  const run = location.hash ? runs.find(candidate => candidate.key === fragment.get('run')) : runs.at(-1);
  if (!run) return;
  if (!visibleRuns.includes(run)) resetFilters();
  inspectRun(run, fragment.get('task'), false);
}

byId('reset-filters').addEventListener('click', resetFilters);
byId('run').addEventListener('change', () => {
  writeFragment(byId('run').value);
  render();
});
window.addEventListener('popstate', restoreFragment);
window.addEventListener('hashchange', restoreFragment);""",
        ),
        (
            "function inspectRun(run, taskId) {",
            """function inspectRun(run, taskId, updateFragment = true) {
  if (updateFragment) writeFragment(run.key, taskId);""",
        ),
        (
            "  body.append(meta);",
            """  const run = selectedRun;
  const taskLink = element('a', 'Ссылка на задачу');
  taskLink.href = '#run=' + encodeURIComponent(run.key) + '&task=' + encodeURIComponent(task.id);
  taskLink.addEventListener('click', event => {
    event.preventDefault();
    history.pushState(null, '', taskLink.href);
    inspectRun(run, task.id);
  });
  body.append(taskLink, meta);""",
        ),
        ("filteredRuns();\n</script>", "filteredRuns();\nif (location.hash) restoreFragment();\n</script>"),
    ]


INITIAL_FOLLOWUPS = (
    """Check the report's deep-link and filter interactions after the repair. A fresh
load or browser Back/Forward to a valid run fragment should restore the run.
A task fragment should expand the matching details and focus the summary.
A missing task should focus the run heading. Reveal a known run hidden by
the filters, preserve filters when the target is already visible, and keep
the default view usable for unknown or malformed fragments. Check your patch
for regressions in these paths and change main.py only if needed.""",
    """Check for regressions in the original report controls. The measurement status
filter acts before the period limit. Reset restores all history filters while
retaining the selected run when visible, the theme and the chosen metrics.
Empty history must still load. Run 'python3 main.py' by itself via Bash and
check the JSON patch protocol, then summarize the browser behavior addressed.
Keep any final changes in main.py.""",
)


def initial_source(seed: int) -> str:
    """Observe the starter bug in Chromium before composing the first user turn."""
    patches = _seeded_patches()
    encoded = json.dumps(patches, ensure_ascii=False)
    checks = workload.verify_patches(encoded, seed)
    failures = {check["name"] for check in checks if check["passed"] is False}
    if failures != {"history_and_task_links"}:
        raise RuntimeError("The seeded report did not reproduce the intended browser bug.")
    entries = ",\n".join(f"    [r'''{anchor}''', r'''{replacement}''']"
                          for anchor, replacement in patches)
    main_py = f"import json\n\nPATCHES = [\n{entries}\n]\n\nprint(json.dumps(PATCHES))\n"
    prompt = (
        "The standalone context benchmark report has a navigation regression. "
        f"The original generator is {workload.REPORT_PATH}. Existing main.py applies the "
        "current report edits. Use the real Playwright result below to repair "
        "the history sequence. A single task-link click must create one history entry "
        "and the resulting fragment must use URLSearchParams encoding. Preserve the "
        "original selection when returning to the initial unfragmented URL.\n\n"
        f"{_feedback(checks)}\n\n"
        "Edit only main.py. It takes no arguments and prints JSON [find, replacement] "
        "pairs for the report's raw HTML template. Each find must match exactly once "
        "after earlier replacements. Leave __REPORT_DATA__ and the Python data "
        "pipeline intact. Use no network or dependencies and keep stdout below 64 KiB. "
        "Run 'python3 main.py' by itself via Bash. Follow-up turns cover deeper "
        "navigation behavior and the original report controls."
    )
    return _source(seed, "bug2", main_py, prompt + "\n" + GUIDE, INITIAL_FOLLOWUPS)
