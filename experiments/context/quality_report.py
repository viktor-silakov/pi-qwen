#!/usr/bin/env python3
"""Постройте отчёт о качестве и времени по локальным данным practice_run."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from html import escape
import json
import math
import os
from pathlib import Path
from statistics import median
from urllib.parse import quote


DEFAULT_DATA = Path(__file__).resolve().parents[2] / ".state" / "practice"
DEFAULT_BASELINE = "adaptive-auto"
DEFAULT_PROFILES = (DEFAULT_BASELINE, "classic", "adaptive", "auto")


def documents(folder):
    for path in sorted(folder.glob("*.json")):
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
        if isinstance(value, dict):
            yield path, value


def number(value):
    if type(value) in (int, float) and value >= 0 and (type(value) is int or math.isfinite(value)):
        return value
    return None


def count(value):
    return value if type(value) is int and value >= 0 else None


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=timezone.utc)
    except (AttributeError, ValueError, OverflowError):
        return datetime.min.replace(tzinfo=timezone.utc)


def configuration(run):
    settings = run.get("settings") or {}
    required = settings.get("memory"), run.get("model"), settings.get("effort")
    if all(isinstance(value, str) and value for value in required):
        return (*required, run.get("context"), run.get("fork"))
    return None


@dataclass
class Group:
    path: Path
    record: dict
    attempts: list
    config: tuple | None
    workload: str | None
    tasks: tuple
    first: int | None
    timeouts: int | None

    @property
    def profile(self):
        return self.record.get("profile", self.record.get("harness"))

    @property
    def n_tasks(self):
        return count(self.record.get("n_tasks"))

    @property
    def accepted(self):
        return count(self.record.get("accepted"))

    @property
    def budget(self):
        return number(self.record.get("budget_seconds"))

    @property
    def elapsed(self):
        return number(self.record.get("elapsed_seconds"))

    @property
    def clean(self):
        return self.record.get("clean") is True

    @property
    def tokens(self):
        return number((self.record.get("metrics") or {}).get("total_tokens"))

    @property
    def comparable(self):
        return (bool(self.config and self.workload and self.tasks and self.budget and self.n_tasks)
                and self.accepted is not None and self.accepted <= self.n_tasks)

    @property
    def slot(self):
        return self.record["suite"], self.record["seed"], self.budget, self.workload, self.tasks


def task_sets(attempts, expected):
    sets = []
    if not attempts or any(attempt is None for attempt in attempts):
        return ()
    for _, run in attempts:
        rows = run.get("tasks")
        if not isinstance(rows, list) or len(rows) != expected:
            return ()
        if not all(isinstance(task, dict) and all(isinstance(task.get(key), str) and task[key]
                                                   for key in ("id", "version")) for task in rows):
            return ()
        tasks = tuple(sorted((task["id"], task["version"]) for task in rows))
        ids = {task_id for task_id, _ in tasks}
        if len(ids) != expected or (sets and ids != {task_id for task_id, _ in sets[0]}):
            return ()
        sets.append(tasks)
    # Repair versions differ by design. Match the original tasks across profiles.
    return sets[0]


def load(data):
    runs = {run.get("id", path.stem): (path, run) for folder in ("failed", "history")
            for path, run in documents(data / folder) if isinstance(run.get("id", path.stem), str)}
    groups = []
    referenced = set()
    skipped = 0
    for path, record in documents(data / "groups"):
        profile = record.get("profile", record.get("harness"))
        suite, seed = record.get("suite"), record.get("seed")
        if (not isinstance(profile, str) or not profile.strip() or not isinstance(suite, str)
                or not suite.strip() or type(seed) is not int or seed < 0):
            skipped += 1
            continue
        attempts = []
        ids = record.get("ids")
        seen = set()
        if isinstance(ids, list):
            for index, run_id in enumerate(ids, 1):
                attempt = runs.get(run_id) if isinstance(run_id, str) and run_id not in seen else None
                if attempt is not None:
                    run = attempt[1]
                    if run.get("practice_group", path.stem) == path.stem and run.get("attempt", index) == index:
                        seen.add(run_id)
                        referenced.add(run_id)
                    else:
                        attempt = None
                attempts.append(attempt)
        config = workload = first = None
        n_tasks = count(record.get("n_tasks"))
        if attempts and attempts[0] is not None:
            initial = attempts[0][1]
            config = configuration(initial)
            if any(attempt is None or configuration(attempt[1]) != config for attempt in attempts):
                config = None
            workload = (initial.get("settings") or {}).get("workload_sha256")
            if not isinstance(workload, str):
                workload = None
            tasks = initial.get("tasks")
            if isinstance(tasks, list) and len(tasks) == n_tasks and all(isinstance(task, dict) for task in tasks):
                first = sum(task.get("passed") is True for task in tasks)
        if first is None and record.get("first_pass") is True:
            first = n_tasks
        elif first is None and record.get("first_pass") is False and n_tasks == 1:
            first = 0
        timeouts = count((record.get("metrics") or {}).get("timeouts", record.get("timeouts")))
        if timeouts is None and attempts and all(attempt is not None for attempt in attempts):
            timeouts = known_sum(count((task.get("metrics") or {}).get("timeouts"))
                                 for _, run in attempts for task in run.get("tasks", []))
        groups.append(Group(path, record, attempts, config, workload, task_sets(attempts, n_tasks), first, timeouts))
    groups.sort(key=lambda group: (timestamp(group.record.get("recorded_at")), group.path.name))
    return groups, skipped, [(path, run) for run_id, (path, run) in runs.items() if run_id not in referenced]


def profile_order(groups, baseline):
    return tuple(dict.fromkeys((baseline, *DEFAULT_PROFILES, *(group.profile for group in groups))))


def collect_pairs(groups, baseline, profile, config):
    latest = {(group.profile, group.slot): group for group in groups if group.comparable and group.config == config}
    slots = sorted({slot for _, slot in latest})
    return [(slot, latest.get((baseline, slot)), latest.get((profile, slot))) for slot in slots]


def comparisons(groups, baseline):
    settings = sorted({group.config for group in groups if group.comparable}, key=settings_label)
    for config in settings:
        for profile in profile_order(groups, baseline):
            if profile == baseline:
                continue
            slots = collect_pairs(groups, baseline, profile, config)
            if slots:
                yield config, profile, slots


def known_sum(values):
    values = list(values)
    return sum(values) if values and all(value is not None for value in values) else None


def timing(pairs):
    clean = [(base, other) for base, other in pairs
             if base.clean and other.clean and base.elapsed is not None and other.elapsed is not None]
    if not clean:
        return 0, (None, None), (None, None), None
    sides = list(zip(*clean))
    costs = []
    medians = []
    for groups in sides:
        accepted = sum(group.accepted for group in groups)
        costs.append(sum(group.elapsed for group in groups) / accepted if accepted else None)
        medians.append(median(group.elapsed for group in groups))
    return len(clean), costs, medians, median(other.elapsed - base.elapsed for base, other in clean)


def fmt(value):
    if value is None:
        return "—"
    if isinstance(value, int):
        return f"{value:,}".replace(",", " ")
    return f"{value:,.1f}".replace(",", " ").replace(".", ",")


def rate(value, total):
    return f"{value}/{total} · {fmt(100 * value / total)}%" if value is not None and total else "—"


def delta(value, favorable, suffix=""):
    if value is None:
        return "—"
    tone = "gain" if value * favorable > 0 else "loss" if value * favorable < 0 else ""
    sign = "+" if value > 0 else ""
    return f'<span class="{tone}">{sign}{fmt(value)}{suffix}</span>'


def change(base, other, favorable):
    if base is None or other is None:
        return "—" if base is None and other is None else f"{fmt(base)} → {fmt(other)}"
    return f"{fmt(base)} → {fmt(other)} <small>({delta(other - base, favorable)})</small>"


def pair_rate(base, other, n):
    if not n or (base is None and other is None):
        return "—"
    text = f"{rate(base, n)} → {rate(other, n)}"
    return text if base is None or other is None else f"{text} <small>({delta(100 * (other - base) / n, 1, ' п.п.')})</small>"


def settings_label(config):
    return "—" if config is None else " · ".join(str(value) for value in config if value is not None)


def outline(groups, baseline):
    records = []
    for config, profile, slots in comparisons(groups, baseline):
        suites = sorted({slot[0] for slot, _, _ in slots})
        for scope in (None, *suites):
            scoped = [(left, right) for slot, left, right in slots if scope is None or slot[0] == scope]
            pairs = [(left, right) for left, right in scoped if left is not None and right is not None]
            n_tasks = sum(left.n_tasks for left, _ in pairs)

            def sums(attribute):
                return [known_sum(getattr(group, attribute) for group in side) for side in zip(*pairs)] if pairs else [None, None]

            time_count, costs, medians, time_delta = timing(pairs)
            records.append([
                len(records) + 1, escape(profile), escape(scope or "Все наборы"), escape(settings_label(config)),
                f"{len(pairs)}/{len(scoped)}", pair_rate(*sums("accepted"), n_tasks), pair_rate(*sums("first"), n_tasks),
                change(*sums("timeouts"), -1), time_count, change(*costs, -1), change(*medians, -1),
                delta(time_delta, -1, " с"), change(*sums("tokens"), -1),
            ])
    return records


def coverage(groups, baseline):
    records = []
    for config, profile, slots in comparisons(groups, baseline):
        for slot, base, other in slots:
            suite, seed, budget, workload, _ = slot
            paired = base is not None and other is not None
            detail = ("есть пара" if paired else "нет обеих групп" if base is None and other is None
                      else "нет контроля" if base is None else "нет кандидата")
            records.append([
                len(records) + 1, seed, escape(suite), escape(profile), escape(settings_label(config)),
                f'{fmt(budget)} с · <small title="{escape(workload, quote=True)}">{escape(workload[:12])}</small>', detail,
                pair_rate(base.accepted, other.accepted, base.n_tasks) if paired else "—",
                change(base.timeouts, other.timeouts, -1) if paired else "—",
                delta(timing([(base, other)])[-1], -1, " с") if paired else "—",
            ])
    return records


def link(path, data, prefix, label):
    target = quote(path.relative_to(data).as_posix())
    return f'<a href="{prefix}/{target}">{escape(label)}</a>'


def group_records(groups, data, prefix):
    records = []
    for group in reversed(groups):
        links = [link(group.path, data, prefix, "Группа")]
        issues = []
        for index, attempt in enumerate(group.attempts, 1):
            if attempt is not None:
                links.append(link(attempt[0], data, prefix, f"Попытка {index}"))
            else:
                issues.append(f"нет попытки {index}")
        if not group.comparable:
            issues.append("нет данных для пары")
        if group.timeouts:
            issues.append("таймаут")
        clean = group.record.get("clean")
        issues.append("чисто" if clean is True else "помехи" if clean is False else "условия неизвестны")
        records.append([
            len(records) + 1, group.record["seed"], escape(group.record["suite"]), escape(group.profile),
            escape(settings_label(group.config)), fmt(group.budget), rate(group.accepted, group.n_tasks),
            rate(group.first, group.n_tasks), fmt(group.timeouts), fmt(group.elapsed), ", ".join(issues),
            fmt(count(group.record.get("auto_stops"))), fmt(group.tokens), " · ".join(links),
        ])
    return records


def table(headers, records):
    if not records:
        return "<p>Пока нет данных.</p>"
    head = "".join(f'<th scope="col">{escape(str(label))}</th>' for label in headers)
    body = "".join("<tr>" + "".join(f"<td>{value}</td>" for value in record) + "</tr>" for record in records)
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def render(data, *, baseline=DEFAULT_BASELINE, data_link="."):
    groups, skipped, orphaned = load(data)
    prefix = escape(data_link, quote=True)
    return f"""<!doctype html>
<html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Качество практических прогонов</title>
<style>
:root {{color-scheme:light dark;--bg:#f5f7fb;--panel:#fff;--fg:#18243b;--muted:#53637b;--line:#d2dce9;--green:#126b42;--red:#ac2837;--link:#254cc1}}
@media(prefers-color-scheme:dark) {{ :root {{--bg:#101722;--panel:#182233;--fg:#eef4ff;--muted:#afbed2;--line:#344461;--green:#75dfa7;--red:#ffadb0;--link:#a8baff}} }}
* {{box-sizing:border-box}} body {{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}}
main {{margin:auto;max-width:1650px;padding:clamp(.8rem,3vw,2rem)}} h1,h2 {{margin:.2em 0 .5em}}
h1 {{font-size:clamp(1.6rem,4vw,2.5rem)}} p {{color:var(--muted);margin:.3em 0 1em;max-width:96ch}}
section {{margin-bottom:1.8rem}} .scroll {{overflow:auto;border:1px solid var(--line);border-radius:.55rem;background:var(--panel)}}
table {{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums;font-size:.86rem}}
th,td {{padding:.48rem .65rem;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}}
small {{color:var(--muted)}} .gain {{color:var(--green)}} .loss {{color:var(--red)}} a {{color:var(--link)}}
</style>
<main><h1>Качество практических прогонов</h1>
<p>Контроль {escape(baseline)}. Профили {escape(", ".join(profile_order(groups, baseline)))}.
Для пары нужны одинаковые набор, seed, бюджет, настройки, задачи и хэш исходного задания.
При повторе используется последняя полная группа с теми же параметрами.</p>
<section><h2>Принятые задачи и время</h2>
<p>Доля принятых в срок и таймауты включают все пары. Время на продукт рассчитано по парам, чистым с обеих
сторон. Сумма полного времени этих групп включает провалы, проверки и повторы и делится на число
принятых задач. Медиана Δ рассчитана по разницам внутри чистых пар.</p>
{table(["#", "Профиль", "Набор", "Настройки", "Пары", "Принято в срок", "С первого раза", "Таймауты",
        "Чистые пары со временем", "Секунд на продукт", "Медианы времени, с", "Медиана Δ, с", "Токены"],
       outline(groups, baseline))}
</section><section><h2>Покрытие по seed</h2>
<p>Хэш относится к исходной попытке, в том числе у групп с исправлением.</p>
{table(["#", "Seed", "Набор", "Профиль", "Настройки", "Бюджет и хэш", "Покрытие", "Принято в срок",
        "Таймауты", "Δ времени"], coverage(groups, baseline))}
</section><section><h2>Все группы</h2>
{f'<p>Групп без профиля, набора или seed: {skipped}.</p>' if skipped else ''}
{table(["#", "Seed", "Набор", "Профиль", "Настройки", "Бюджет, с", "Принято", "С первого раза",
        "Таймауты", "Полное время, с", "Условия", "Автостопы", "Токены", "Исходники"], group_records(groups, data, prefix))}
{('<h3>Попытки без найденной группы</h3><ul>' +
  ''.join(f'<li>{link(path, data, prefix, path.name)}</li>' for path, _ in sorted(orphaned)) + '</ul>') if orphaned else ''}
</section></main></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=DEFAULT_DATA, help="Папка с groups, history и failed")
    parser.add_argument("--output", type=Path, help="По умолчанию quality.html рядом с данными")
    parser.add_argument("--baseline", default=DEFAULT_BASELINE, help="Имя контрольного профиля")
    args = parser.parse_args(argv)
    output = args.output or args.data / "quality.html"
    output.parent.mkdir(parents=True, exist_ok=True)
    data_link = quote(os.path.relpath(args.data.resolve(), output.resolve().parent))
    output.write_text(render(args.data, baseline=args.baseline, data_link=data_link), encoding="utf-8")
    print(output)


if __name__ == "__main__":
    main()
