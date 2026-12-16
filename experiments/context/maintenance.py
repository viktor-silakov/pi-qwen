"""Small staged maintenance tasks based on isolated pi-qwen source excerpts."""

import ast
import json
import random

from tasks import Case, _check


# From experiments/context/report.py. The adapter keeps report rendering out of the task.
REPORT_STARTER = '''import json
import math
import sys


def number(value):
    if type(value) in (int, float) and math.isfinite(value) and value >= 0:
        return value
    return None


def main():
    print(json.dumps([number(value) for value in json.load(sys.stdin)]))


if __name__ == "__main__":
    main()
'''


# From qwen4_common.py. No server, client, or network code is needed here.
SAMPLING_STARTER = '''import json
import math
import sys


def validate_sampling(sampling):
    for name, value in sampling.items():
        if name not in ("temperature", "top_p", "top_k", "seed", "repetition_penalty"):
            raise ValueError(f"unsupported sampling option: {name}")
        if type(value) not in (float, int) or not math.isfinite(value) or value < 0:
            raise ValueError(f"invalid {name}")
        if name in ("seed", "top_k") and type(value) is not int:
            raise ValueError(f"{name} must be an integer")
        if name == "temperature" and value > 2:
            raise ValueError("temperature must be between 0 and 2")
        if name == "top_p" and not 0 < value <= 1:
            raise ValueError("top_p must be greater than 0 and at most 1")
        if name == "repetition_penalty" and value == 0:
            raise ValueError("repetition_penalty must be positive")


def main():
    results = []
    for sampling in json.load(sys.stdin):
        try:
            validate_sampling(sampling)
        except ValueError as error:
            results.append(str(error))
        else:
            results.append(None)
    print(json.dumps(results))


if __name__ == "__main__":
    main()
'''


def _case(name, inputs, expected):
    return Case(name, json.dumps(inputs) + "\n", json.dumps(expected) + "\n")


def _test_source(cases):
    lines = ["import subprocess", "import sys", "import unittest", "", "", "class Acceptance(unittest.TestCase):"]
    for case in cases:
        lines.extend((
            f"    def test_{case.name}(self):",
            f'        result = subprocess.run([sys.executable, "main.py"], input={case.stdin!r},',
            "                                text=True, capture_output=True, timeout=3)",
            '        self.assertEqual((result.returncode, result.stdout, result.stderr),',
            f'                         (0, {case.stdout!r}, ""))',
            "",
        ))
    return "\n".join(lines)


def _task(version, starter, visible, hidden, stages):
    def check(run):
        return _check(run, (*visible, *hidden))

    return {
        "version": version,
        "prompt": stages[0],
        "followups": stages[1:],
        "files": {"main.py": starter, "test_acceptance.py": _test_source(visible)},
        "writable": ["main.py"],
        "artifacts": ["main.py"],
        "check": check,
    }


def _check_sampling_source(source):
    options = {"temperature", "top_p", "top_k", "seed", "repetition_penalty"}
    try:
        module = ast.parse(source)
        function = next(node for node in module.body if isinstance(node, ast.FunctionDef)
                        and node.name == "validate_sampling")
        function_nodes = list(ast.walk(function))
        mappings = set()
        for node in [*module.body, *function_nodes]:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or not isinstance(node.value, ast.Dict):
                continue
            keys = node.value.keys
            if len(keys) != len(options) or not all(isinstance(key, ast.Constant)
                                                     and isinstance(key.value, str) for key in keys):
                continue
            if {key.value for key in keys} == options:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                mappings.update(target.id for target in targets if isinstance(target, ast.Name))
        passed = any(
            (isinstance(node, ast.Subscript) and isinstance(node.value, ast.Name) and node.value.id in mappings)
            or (isinstance(node, ast.Attribute) and node.attr in {"get", "__getitem__"}
                and isinstance(node.value, ast.Name) and node.value.id in mappings)
            for node in function_nodes
        )
    except (SyntaxError, ValueError, RecursionError, StopIteration):
        passed = False
    return [{"name": "sampling_rule_mapping", "passed": passed,
             "error": "" if passed else "validate_sampling must use a mapping for the five supported options."}]


def tasks_for_seed(seed: int) -> dict:
    rng = random.Random(seed)
    huge = 10 ** rng.randint(330, 410)
    exact = 2 ** rng.randint(54, 100) + 1
    sample_seed = rng.randint(1, 9_999)
    report_visible = (
        _case("overflow", [10 ** 400, 9], [None, 9]),
        _case("ordinary", [0, 1.5, -4, True, "3", None], [0, 1.5, None, None, None, None]),
    )
    report_hidden = (
        _case("exact_integers", [exact, 10 ** 308, huge, -huge], [exact, 10 ** 308, None, None]),
        _case("mixed_nonfinite", [float("inf"), float("-inf"), float("nan"), {}, [], False, 0.25],
              [None, None, None, None, None, None, 0.25]),
    )
    sampling_visible = (
        _case("valid", [{}, {"temperature": 2, "top_p": 1, "seed": 0, "top_k": 0, "repetition_penalty": 1}],
              [None, None]),
        _case("errors", [{"temperature": 3}, {"top_p": 0}, {"seed": 3.0}, {"other": 0}],
              ["temperature must be between 0 and 2", "top_p must be greater than 0 and at most 1",
               "seed must be an integer", "unsupported sampling option: other"]),
    )
    sampling_hidden = (
        _case("boundaries", [
            {"temperature": 0, "top_p": 0.01, "seed": sample_seed, "top_k": 1, "repetition_penalty": 0.01},
            {"temperature": -1}, {"top_k": True}, {"top_k": 4.0}, {"top_p": 1.01}, {"repetition_penalty": 0},
        ], [None, "invalid temperature", "invalid top_k", "top_k must be an integer",
            "top_p must be greater than 0 and at most 1", "repetition_penalty must be positive"]),
        _case("validation_order", [
            {"seed": -1.0, "other": 0}, {"other": 0, "seed": -1.0}, {"seed": "1"},
            {"temperature": float("inf")}, {"top_p": float("nan")}, {"repetition_penalty": -1},
        ], ["invalid seed", "unsupported sampling option: other", "invalid seed", "invalid temperature",
            "invalid top_p", "invalid repetition_penalty"]),
    )
    version = f"1.seed{seed}"
    return {
        "report-number-overflow": _task(version, REPORT_STARTER, report_visible, report_hidden, [
            "Reproduce the metrics crash in the extracted report.number helper. Read main.py and run "
            "`python3 -m unittest -q test_acceptance.Acceptance.test_overflow` in Bash. "
            "Report the cause briefly and wait before editing.",
            "Fix number() in main.py. Values outside the finite float range are unusable and should "
            "return None without dropping subsequent metrics. Preserve accepted ints as ints with exact "
            "precision. Run `python3 -m unittest -q test_acceptance.Acceptance.test_overflow` in Bash.",
            "Check that negative values, booleans, nonnumeric values and nonfinite floats remain rejected. "
            "Change only main.py and keep its stdin/stdout protocol. Run `python3 -m unittest -q test_acceptance` in Bash.",
        ]),
        "sampling-validation-refactor": _task(version, SAMPLING_STARTER, sampling_visible, sampling_hidden, [
            "Read the extracted validate_sampling() from qwen4_common.py in main.py. "
            "Run `python3 -m unittest -q test_acceptance` in Bash to establish the baseline. "
            "Identify common checks and option-specific rules. Wait before editing.",
            "Refactor validate_sampling() in main.py into a small common validation loop and a single "
            "mapping of supported options to option-specific rules. Keep the same option names, bounds, "
            "exception messages, first-error order and CLI. Run `python3 -m unittest -q test_acceptance.Acceptance.test_errors` in Bash.",
            "Review the refactor for boolean handling, integer-only options and first-error order. "
            "Keep changes in main.py and run `python3 -m unittest -q test_acceptance` in Bash.",
        ]) | {"check_source": _check_sampling_source},
    }
