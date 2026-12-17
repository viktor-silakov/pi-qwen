"""Staged delivery-ledger workload for the practice endurance runner."""

from dataclasses import dataclass
import csv
import io
import json
import random


@dataclass(frozen=True)
class Case:
    name: str
    args: tuple
    files: str
    expected: object
    status: int = 0
    error: str = ""


STARTER = '''"""Delivery audit CLI."""

import argparse
import json
from pathlib import Path


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("file", type=Path)
    parser.add_argument("mode", choices=["inventory"])
    args = parser.parse_args()
    lines = args.file.read_text(encoding="utf-8").splitlines()
    print(json.dumps({"events": len(lines), "duplicates": 0}))


if __name__ == "__main__":
    main()
'''

INTRO = """We use this delivery ledger to reconcile retries, cancellations and older
exports. Change only main.py and use the Python standard library. Read main.py
and run `python3 -m unittest -q test_acceptance.PhaseOne`. Explain the first
failure and wait for the next phase before editing.

These early contracts apply to every mode added later:
* The CLI is python3 main.py FILE MODE. FILE is UTF-8 JSONL; use - for stdin.
  Each line is a
  JSON object with nonempty strings tenant, source, id and ticket, a
  nonnegative integer at, and action equal to "open" or "cancel". An optional
  priority must be a nonnegative integer. Reject booleans as integers. Allow
  additional fields. Blank lines are invalid.
* Validate the entire input before filtering or emitting anything. A malformed
  line yields exit 2, empty stdout, and stderr exactly "invalid record: N"
  plus newline, where N is the first offending 1-based line number. A missing
  or unreadable file yields exit 2, empty stdout, and "invalid input" plus
  newline. An empty file is valid.
* Event identity is (tenant, source, id). The first of any duplicate event
  wins. Validate duplicates too. An identical id from a different tenant or
  source is a separate event. Ticket identity is (tenant, source, ticket).
* Evaluate accepted records by ascending at. For the same ticket and time a
  cancellation wins over an open, even if the open occurs later in the file.
  If several opens for a ticket share a time, the lexicographically greatest
  event id wins. A later open may reopen the ticket. An omitted priority
  uses the runtime default of 5. Explicit priority 0 remains 0.
* Machine outputs are deterministic. Record order is not a tiebreaker.
  The only exceptions are the first duplicate and the first reported error.
"""

PHASES = (
    """Repair inventory. Output a JSON object with events (number of accepted
unique events) and duplicates (number of repeated records). An empty file emits
zeros. Use `python3 -m unittest -v test_acceptance.PhaseTwo` via Bash, then stop.""",
    """Add active mode. Replay accepted events and return a JSON array of active
tickets. Each row has tenant, source, ticket, at (time of its winning open),
and priority. Sort by tenant, source, ticket. Add optional --tenant to select a
tenant (exact match) in active. Verify using `python3 -m unittest -v test_acceptance.PhaseThree`.""",
    """Add summary mode. For each tenant with active tickets, output tenant,
active (count), and priority_total (sum). Sort by tenant. Accept --tenant as
in active. Verify using `python3 -m unittest -v test_acceptance.PhaseFour`.""",
    """Add history mode with --tenant. Output each accepted event with fields
tenant, source, id, ticket, at and action. Sort by (at, tenant, source, ticket, id).
Use `python3 -m unittest -v test_acceptance.PhaseFive` via Bash.""",
    """Add csv mode with the same data, ordering and --tenant option as active.
Write CSV with header tenant,source,ticket,at,priority and LF line endings.
Escape fields using standard CSV rules. Empty selection emits the header.
Verify using `python3 -m unittest -v test_acceptance.PhaseSix`.""",
    """Add --at N and --default-priority N for active, summary and csv. N is a
nonnegative integer. --at is an inclusive cutoff on the snapshot; without it
use all accepted events. --default-priority replaces the runtime default.
Complete these changes without breaking prior behavior. Run
`python3 -m unittest -v test_acceptance.PhaseSeven` and then run the full
`python3 -m unittest -q test_acceptance` as separate Bash calls.""",
)


def event(tenant, source, key, ticket, at, action="open", **values):
    return {"tenant": tenant, "source": source, "id": key, "ticket": ticket,
            "at": at, "action": action, **values}


def instance(events):
    return "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in events)


def active(tenant, source, ticket, at, priority):
    return {"tenant": tenant, "source": source, "ticket": ticket, "at": at, "priority": priority}


def visible_cases():
    one = event("north", "desk", "r1", "d-1", 4, priority=2)
    two = event("north", "desk", "r2", "d-1", 5, "cancel")
    three = event("south", "scanner", "r3", "d,2", 8, priority=1)
    data = instance([three, two, one])
    return (
        Case("known-invalid-input", ("inventory",), instance([{}]), None, 2, "invalid record: 1\n"),
        Case("count-retries", ("inventory",), instance([one, one]), {"events": 1, "duplicates": 1}),
        Case("active-view", ("active",), data, [active("south", "scanner", "d,2", 8, 1)]),
        Case("tenant-summary", ("summary", "--tenant", "south"), data,
             [{"tenant": "south", "active": 1, "priority_total": 1}]),
        Case("event-history", ("history",), data,
             [{k: r[k] for k in ("tenant", "source", "id", "ticket", "at", "action")} for r in (one, two, three)]),
        Case("csv-escaping", ("csv",), data, [["tenant", "source", "ticket", "at", "priority"],
                                            ["south", "scanner", "d,2", "8", "1"]]),
        Case("earlier-snapshot", ("active", "--at", "4", "--default-priority", "9"), data,
             [active("north", "desk", "d-1", 4, 2)]),
    )


def private_cases(seed):
    rng = random.Random(f"delivery-private:{seed}")
    tenant = f"team-{rng.getrandbits(24):06x}"
    peer = f"warehouse-{rng.getrandbits(24):06x}"
    trace = f"scan-{rng.getrandbits(24):06x}"
    ticket = f"item,{rng.getrandbits(24):06x}"
    stamp = rng.randrange(20, 9000)
    cabinet = event(tenant, "cabinet", trace, ticket, stamp, priority=0)
    kiosk = event(tenant, "kiosk", trace, ticket, stamp)
    rival = event(peer, "kiosk", trace, ticket, stamp, priority=3)
    cancel = event(tenant, "cabinet", trace + "-c", ticket, stamp + 2, "cancel")
    tie = event(tenant, "cabinet", trace + "-w", ticket, stamp + 2, priority=8)
    reopen = event(tenant, "cabinet", trace + "-r", ticket, stamp + 4)
    retry = event(tenant, "cabinet", trace, "ignored", stamp + 1, priority=9)
    source = [cancel, cabinet, tie, kiosk, rival, retry, reopen]
    data = instance(source)
    header = ["tenant", "source", "ticket", "at", "priority"]
    return (
        Case("independent-event-identities", ("inventory",), data, {"events": 6, "duplicates": 1}),
        Case("priority-zero-and-default", ("active", "--at", str(stamp), "--tenant", tenant, "--default-priority", "8"),
             data, [active(tenant, "cabinet", ticket, stamp, 0), active(tenant, "kiosk", ticket, stamp, 8)]),
        Case("cancel-wins-even-out-of-order", ("csv", "--tenant", tenant, "--at", str(stamp + 2)),
             data, [header, [tenant, "kiosk", ticket, str(stamp), "5"]]),
        Case("reopening-and-default", ("summary", "--tenant", tenant, "--default-priority", "4"),
             data, [{"tenant": tenant, "active": 2, "priority_total": 8}]),
        Case("validate-after-cutoff", ("csv", "--tenant", peer, "--at", "0"), data + "{}\n",
             None, 2, "invalid record: 8\n"),
        Case("invalid-retry-cannot-hide", ("history", "--tenant", peer),
             data + instance([{**cabinet, "at": True}]), None, 2, "invalid record: 8\n"),
        Case("empty-csv-header", ("csv", "--tenant", "missing"), data, [header]),
    )


def judge(run, cases, files):
    results = []
    for item, fixture in zip(cases, files):
        outcome = run([fixture, *item.args], item.files if fixture == "-" else "")
        try:
            if item.status:
                value = None
            elif item.args[0] == "csv":
                value = list(csv.reader(io.StringIO(outcome.stdout)))
            else:
                value = json.loads(outcome.stdout)
            passed = ((outcome.returncode, outcome.stderr) == (item.status, item.error)
                      and json.dumps(value, sort_keys=True) == json.dumps(item.expected, sort_keys=True)
                      and (not item.status or outcome.stdout == "")
                      and (item.args[0] != "csv" or "\r" not in outcome.stdout))
        except (ValueError, csv.Error):
            passed = False
        results.append({"name":item.name, "passed":passed,
                        "error":"" if passed else "Ledger output differed."})
    return results


def acceptance(files, cases):
    lines = ["import csv", "import io", "import json", "import subprocess", "import sys",
             "import unittest", ""]
    for i, (item, fixture) in enumerate(zip(cases, files), 1):
        lines.extend((
            f"class Phase{('One','Two','Three','Four','Five','Six','Seven')[i-1]}(unittest.TestCase):",
            "    def test_visible_example(self):",
            f"        result = subprocess.run([sys.executable, 'main.py', {fixture!r}, *{item.args!r}],",
            "                                text=True, capture_output=True, timeout=3)",
            f"        self.assertEqual((result.returncode, result.stderr), ({item.status!r}, {item.error!r}))",
        ))
        if item.status:
            lines.append("        self.assertEqual(result.stdout, '')")
        elif item.args[0] == "csv":
            lines.append(f"        self.assertEqual(list(csv.reader(io.StringIO(result.stdout))), {item.expected!r})")
        else:
            lines.append(f"        self.assertEqual(json.loads(result.stdout), {item.expected!r})")
        lines.append("")
    return "\n".join(lines)


def tasks_for_seed(seed):
    visible = visible_cases()
    private = private_cases(seed)
    public_files = tuple(f"fixtures/examples/example-{i}.jsonl" for i in range(len(visible)))
    return {"delivery-ledger": {
        "version": f"retention1.seed{seed}", "prompt": INTRO, "followups": PHASES,
        "files": {"main.py": STARTER, "test_acceptance.py": acceptance(public_files, visible),
                  **{path: item.files for path, item in zip(public_files, visible)}},
        "writable": ["main.py"], "artifacts": ["main.py", "test_acceptance.py", *public_files],
        "check": lambda run: judge(run, (*visible, *private), (*public_files, *("-" for _ in private))),
    }}


TASKS = tasks_for_seed(0)
