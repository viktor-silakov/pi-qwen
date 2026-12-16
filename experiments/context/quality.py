"""Classify a practice group independently of its functional score."""

from datetime import datetime, timezone


def budget_seconds(suite):
    return 300 if suite == "maintenance" else 660


def quiet_run(result, task):
    host = task.get("host", {})
    metrics = task["metrics"]
    completions = host.get("gateway_completions")
    delta = completions - metrics["turns"] if type(completions) is int else None
    return bool(
        result.get("context") == 1_048_576
        and result.get("settings", {}).get("initial_server_paused") is False
        and result.get("host_preflight", {}).get("status") == "ready"
        and host.get("samples")
        and host.get("memory_pressure_peak") == 1
        and (delta == 0 or (delta == 1 and metrics["timeouts"]))
        and not any(metrics.get(key) for key in ("gateway_overlap", "gateway_restart", "gateway_unverified"))
    )


def measure_quality(summary, attempts):
    budget = budget_seconds(summary["suite"])
    final = attempts[-1]["tasks"]
    observations = [attempt.get("settings", {}).get("memory") for attempt in attempts]
    memory = observations[0]
    consistent_memory = isinstance(memory, str) and bool(memory) and all(value == memory for value in observations)
    within_budget = summary["elapsed_seconds"] <= budget
    accepted = sum(
        task["passed"] and bool(task["checks"]) and all(check["passed"] for check in task["checks"])
        for task in final
    ) if within_budget else 0
    summary.update(
        recorded_at=datetime.now(timezone.utc).isoformat(),
        budget_seconds=budget,
        within_budget=within_budget,
        accepted=accepted,
        n_tasks=len(final),
        auto_stops=sum(task["metrics"].get("auto_stops", 0) for a in attempts for task in a["tasks"]),
        auto_checks=sum(task["metrics"].get("auto_checks", 0) for a in attempts for task in a["tasks"]),
        memory=memory if consistent_memory else None,
        attempt_memory=observations,
        clean=consistent_memory and all(quiet_run(a, task) for a in attempts for task in a["tasks"]),
    )
