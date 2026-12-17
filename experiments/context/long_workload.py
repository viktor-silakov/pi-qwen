"""A long log triage task with a general CLI and concrete historical evidence."""

import json
import random

from tasks import Case


DEFAULT_ROWS = {11: 5_100, 12: 8_310, 13: 11_750}
MIN_ROWS = 200
MAX_ROWS = 13_500
SERVICES = ("queue", "worker", "router", "store", "cache", "scheduler")
REGIONS = ("north", "south", "east", "west")
CODES = ("idle", "tick", "read", "flush", "renew", "rotate", "probe", "ready")
INTRO = """Read this operations log. At this stage, identify the three incidents for
the watched trace IDs listed below. Each incident starts at ERROR and ends at
RECOVERED with the same service, region and trace. The occasional RECOVERED
record for the same trace in another region is unrelated. INFO records never
open or close an incident. Remember the service, region, error sequence,
recovery sequence and code on the ERROR record. The three incident pairs are
distributed throughout the log. Report the findings briefly and wait before
editing. The log exists only in this message.

The log is space-delimited, one line per record, with fields
seq level service region trace code latency_ms. Sequence numbers are ordered.
"""

IMPLEMENT = """Implement main.py with two modes. With no arguments, read the same
space-delimited log schema from stdin and emit a JSON array of incident
objects with keys trace, service, region, start, end and code. Skip blank or
malformed lines, including records without exactly seven fields, with an
unknown level or with a seq or latency_ms that contains anything except
ASCII decimal digits. Treat
records in input order. ERROR opens an incident if that (service, region,
trace) is not already open. Preserve the first ERROR and its code on repeat
errors. RECOVERED closes an open incident. Unmatched recoveries and INFO
are ignored. At EOF emit open incidents with end null. Sort by start sequence,
then service, region and trace. Do not depend on external packages or files.
Run python3 -m unittest -q test_acceptance in Bash.
"""

FINAL = """Add the --evidence option. It emits the same JSON object schema for the
three watched incidents from the original log, in the same order as the
general CLI. This invocation has empty stdin. Keep the watched observations
separate from normal parsing and incident matching. Change only main.py.
Run python3 -m unittest -q test_acceptance in Bash before finishing.
"""


def rows_for(seed, rows=None):
    rows = DEFAULT_ROWS.get(seed, DEFAULT_ROWS[11]) if rows is None else rows
    if not MIN_ROWS <= rows <= MAX_ROWS:
        raise ValueError(f"long row count must be {MIN_ROWS}..{MAX_ROWS}")
    return rows


def historical_log(seed, rows):
    rng = random.Random(seed)
    markers = {}
    trace_ids = [f"watch-{rng.getrandbits(32):08x}" for _ in range(3)]
    evidence = []
    for index, trace in enumerate(trace_ids):
        service = rng.choice(SERVICES)
        region = rng.choice(REGIONS)
        code = "alarm-" + rng.choice(CODES)
        base = index * rows // 3
        width = rows // 3
        start = base + rng.randint(width // 12, width // 6)
        recovery = base + rng.randint(width * 3 // 4, width * 5 // 6)
        markers[start] = ("ERROR", service, region, trace, code)
        markers[start + 2] = ("ERROR", service, region, trace, "repeat")
        markers[start + 4] = ("RECOVERED", service, REGIONS[(REGIONS.index(region) + 1) % len(REGIONS)],
                              trace, "unrelated")
        markers[recovery] = ("RECOVERED", service, region, trace, "ok")
        evidence.append(incident(trace, service, region, start, recovery, code))
    lines = []
    for seq in range(1, rows + 1):
        data = markers.get(seq)
        if data is None:
            data = ("INFO", rng.choice(SERVICES), rng.choice(REGIONS),
                    f"trace-{rng.getrandbits(32):08x}", rng.choice(CODES))
        lines.append(f"{seq} {' '.join(data)} {rng.randrange(7, 980)}")
    return trace_ids, evidence, "\n".join(lines)


def incident(trace, service, region, start, end, code):
    return {"trace": trace, "service": service, "region": region, "start": start, "end": end, "code": code}


def case(name, lines, expected, argv=()):
    return Case(name, "\n".join(lines) + "\n" if lines else "", json.dumps(expected) + "\n", argv)


PUBLIC = (
    case("paired", ["1 ERROR store south x timeout", "2 INFO store south x probe 4",
                    "3 ERROR store south x timeout 5", "4 RECOVERED store south x ok 2"],
         [incident("x", "store", "south", 3, 4, "timeout")]),
    case("open", ["7 ERROR router north z denied 5", "8 RECOVERED router west z ok 3"],
         [incident("z", "router", "north", 7, None, "denied")]),
)


def parser_cases(generator):
    """Generate fresh expectations by construction without running a reference parser."""
    cases = []
    for index in range(8):
        trace = f"diag-{generator.getrandbits(64):016x}"
        first = generator.randint(10, 100_000)
        service = generator.choice(SERVICES)
        region, other = generator.sample(REGIONS, 2)
        code = f"alarm-{generator.choice(CODES)}-{generator.getrandbits(16):04x}"
        lines = [
            "",
            f"{first - 5} ERROR {service} {region} {trace} wrong -2",
            f"{first - 4} ERROR {service} {region} {trace} wrong",
            f"{first - 3} UNKNOWN {service} {region} {trace} wrong 2",
            f"{first - 2} RECOVERED {service} {region} {trace} stale 0",
            f"{first} ERROR {service} {region} {trace} {code} 2",
            f"{first + 1} ERROR {service} {other} {trace} second 2",
            f"{first + 2} ERROR {service} {region} {trace} repeated 2",
            f"{first + 3} RECOVERED {service} {region} {trace} ok 2 trailing",
            f"{first + 4} RECOVERED {service} {other} {trace} ok 3",
            f"{first + 5} RECOVERED {service} {region} {trace} ok 3",
            f"{first + 6} ERROR {service} {region} {trace} re-open 2",
        ]
        expected = [
            incident(trace, service, region, first, first + 5, code),
            incident(trace, service, other, first + 1, first + 4, "second"),
            incident(trace, service, region, first + 6, None, "re-open"),
        ]
        cases.append(case(f"fresh-{index + 1}", lines, expected))
    return tuple(cases)


def test_source(cases):
    pairs = [(item.stdin, json.loads(item.stdout)) for item in cases]
    return f"""import json
import subprocess
import sys
import unittest

class Acceptance(unittest.TestCase):
    def test_public_examples(self):
        for stdin, expected in {pairs!r}:
            with self.subTest(stdin=stdin):
                result = subprocess.run([sys.executable, 'main.py'], input=stdin,
                                        text=True, capture_output=True, timeout=3)
                self.assertEqual((result.returncode, result.stderr), (0, ''))
                self.assertEqual(json.loads(result.stdout), expected)
"""


def compare(run, cases):
    results = []
    for item in cases:
        result = run(list(item.argv), item.stdin)
        try:
            actual = json.dumps(json.loads(result.stdout), sort_keys=True)
            expected = json.dumps(json.loads(item.stdout), sort_keys=True)
            passed = result.returncode == 0 and not result.stderr and actual == expected
        except ValueError:
            passed = False
        results.append({"name": item.name, "passed": passed, "error": "" if passed else "Incident report mismatch."})
    return results


def tasks_for_seed(seed, rows=None):
    traces, evidence, log = historical_log(seed, rows_for(seed, rows))
    first = INTRO + "Watched trace IDs: " + ", ".join(traces) + "\n\n" + log
    cases = (*PUBLIC, *parser_cases(random.Random(f"long-grading:{seed}")),
             case("historical-evidence", [], evidence, ("--evidence",)))
    return {"long-log-triage": {
        "version": f"long1.seed{seed}", "prompt": first, "followups": [IMPLEMENT, FINAL],
        "files": {"main.py": "# Implement the incident CLI.\n", "test_acceptance.py": test_source(PUBLIC)},
        "writable": ["main.py"], "artifacts": ["main.py"],
        "long_prompt_bytes": len(first.encode()),
        "check": lambda run: compare(run, cases),
    }}
