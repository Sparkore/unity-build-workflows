#!/usr/bin/env python3
"""Looks for what is no bug yet but got worse: compares a run with the builds before it.

  find_suspects.py --results qa-out/<run> --build build.json --config <project>/qa.json --history <file>

Writes suspects.json, and usual.json with what the last builds had, next to suite.json (read by post_results_discord.py). Never fails a run: every test can pass and a build still be
suspect. The history is a small file on the runner PC, outside the checkout; no GitHub cache. Compared with the median of the last
builds, for the same test on the same device, once there are MIN_BUILDS of them.

The size of a build has no noise, so it is compared with the smallest of the last builds (`"with": "smallest"`), from the 2nd build on. The
median hides growth: after a build got much smaller it stays high for weeks, and it follows a build that grows a little every day.

A finding needs `percent` AND `least` (a small number moves by many percent for nothing), `builds` times in a row for what is noisy.
What was reported once is the new normal, so a build that stays bigger is reported once and not every day. `max` is a limit of its own
and needs no history. The project changes any of it in qa.json, or switches a metric off:

  "suspects": { "size": { "percent": 3, "max": 180 }, "hitches": false }
"""
import argparse
import json
import os
import statistics
import sys
from pathlib import Path

KEEP, MIN_BUILDS = 15, 5
MIN_USUAL = 3   # builds before "usually" is said
METRICS = {
    "size": {"title": "Build size", "unit": "MB", "percent": 5, "least": 5, "with": "smallest"},
    "fps": {"title": "FPS", "unit": "fps", "percent": 15, "least": 5, "builds": 2, "lower": True},
    "hitches": {"title": "Frames over 100 ms", "unit": "", "percent": 50, "least": 5, "builds": 2},
    "memory": {"title": "Memory", "unit": "MB", "percent": 10, "least": 30},
    "metric": {"title": "Measured by the test", "unit": "", "percent": 20, "least": 5, "builds": 2, "lower": True},
    "load": {"title": "Start of the game", "unit": "s", "percent": 30, "least": 4, "builds": 2},
    "heat": {"title": "Battery temperature", "unit": "°C", "percent": 15, "least": 4, "max": 43},
}
MIN_FRAMES = 300   # a test of a few seconds says nothing about the frame rate


def measure(suite, build, results):
    """{"metric|test|device": value} of a run. Only of tests that passed: a failed one did something else."""
    values = {}

    def worst(key, value, pick=max):
        if value:
            values[key] = pick(value, values.get(key, value))

    worst("size||", build.get("sizeMb"))
    for plan in suite["plans"]:
        for case in plan["cases"]:
            if case["result"] != "Pass":
                continue
            where, performance = f"{case['id']}|{plan['device']}", case.get("performance") or {}
            if case["id"] == "start":
                if not case.get("launch"):
                    worst(f"load|{where}", case.get("seconds"))
                continue
            worst(f"memory|{where}", performance.get("memoryEndMb"))
            for name, value in (case.get("metrics") or {}).items():
                worst(f"metric|{case['id']} {name}|{plan['device']}", value, min)   # more is better (Core, QaContext.Metric)
            if performance.get("frames", 0) >= MIN_FRAMES and not case.get("metrics"):
                worst(f"fps|{where}", performance.get("averageFps"), min)
                worst(f"hitches|{where}", performance.get("hitches"))
        try:
            samples = json.loads((results / plan["name"] / "device.json").read_text(encoding="utf-8"))
            worst(f"heat||{plan['device']}", max(sample.get("temperature", 0) for sample in samples))
        except (OSError, ValueError):
            pass
    return values


def overall(values):
    """One figure per metric for the whole run, and the tests it is made of."""
    found = {}
    for key, value in values.items():
        metric, test, _ = key.split("|", 2)
        found.setdefault(metric, []).append((test, value))
    how = {"fps": statistics.mean, "hitches": sum, "memory": max, "load": max, "size": max}
    return {metric: (how[metric](value for _, value in tests), sorted(test for test, _ in tests)) for metric, tests in found.items() if metric in how}


def usual(values, number, history):
    """{metric: median of the last builds}, only of builds that played the same tests. The size is the one of the build before."""
    now, builds = overall(values), [overall(entry["values"]) for entry in history.get("builds", []) if entry["build"] != number]
    before = {metric: [build[metric][0] for build in builds if metric in build and build[metric][1] == tests] for metric, (_, tests) in now.items()}
    found = {metric: round(statistics.median(seen), 1) for metric, seen in before.items() if len(seen) >= MIN_USUAL}
    return {**found, "size": before["size"][-1]} if before.get("size") else found


def rules_of(config):
    own = config.get("suspects") if isinstance(config.get("suspects"), dict) else {}
    return {name: {**rule, **(own.get(name) if isinstance(own.get(name), dict) else {})} for name, rule in METRICS.items() if own.get(name) is not False}


def is_worse(rule, value, usual):
    change = (usual - value) if rule.get("lower") else (value - usual)
    return change >= rule["least"] and change * 100 >= rule["percent"] * usual


def compare(values, number, history, rules):
    """The findings, worst place of each metric only. Updates the history."""
    builds = [entry for entry in history.get("builds", []) if entry["build"] != number]
    waiting, normal, found = history.get("waiting", {}), history.get("normal", {}), {}
    for key, value in values.items():
        metric, test, device = key.split("|", 2)
        rule = rules.get(metric)
        if not rule:
            continue
        before = [entry["values"][key] for entry in builds if key in entry["values"]]
        if rule.get("with") == "smallest":
            usual = min(before, default=None)
        else:
            usual = statistics.median(before) if len(before) >= MIN_BUILDS else None
        reported = normal.get(key, {})
        if reported and reported["build"] == number:
            reported = {}                 # the same build again: say it again
        elif reported and usual is not None:
            caught_up = reported["value"] >= usual if rule.get("lower") else reported["value"] <= usual
            if caught_up or not is_worse(rule, value, usual):
                reported = {}             # the median is there too, or the value is back to what it was
                del normal[key]
            else:
                usual = reported["value"]
        over = "max" in rule and value > rule["max"] and not (reported and not is_worse(rule, value, reported["value"]))
        worse = usual is not None and is_worse(rule, value, usual)
        if worse and not over:
            seen = [build for build in waiting.get(key, []) if build != number] + [number]
            waiting[key] = seen
            worse = len(seen) >= rule.get("builds", 1)
        elif not worse:
            waiting.pop(key, None)
        if not (worse or over):
            continue
        waiting.pop(key, None)
        normal[key] = {"value": value, "build": number}
        share = abs(value - usual) / usual if usual else 0
        text = f"{rule['title']}: {f'{usual:g} → ' if usual is not None else ''}{value:g} {rule['unit']}".rstrip()
        text += f" ({'-' if value < usual else '+'}{share:.0%})" if usual else ""
        text += f", limit {rule['max']:g}" if over else ""
        if metric not in found or share > found[metric]["share"]:
            found[metric] = {"metric": metric, "test": test, "device": device, "value": value, "usual": usual, "share": share, "text": text}
    history.update(builds=[*builds, {"build": number, "values": values}][-KEEP:], waiting=waiting, normal=normal)
    return sorted(found.values(), key=lambda one: -one["share"])


def read(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8")) if path else {}
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", type=Path, required=True)
    parser.add_argument("--build", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--history", type=Path, required=True)
    args = parser.parse_args()
    suite, build = read(args.results / "suite.json"), read(args.build)
    if not suite.get("plans"):
        print("No results to compare")
        return 0
    history = read(args.history)
    values, number = measure(suite, build, args.results), str(build.get("build") or "?")
    (args.results / "usual.json").write_text(json.dumps(usual(values, number, history)), encoding="utf-8")
    found = compare(values, number, history, rules_of(read(args.config)))
    args.history.parent.mkdir(parents=True, exist_ok=True)
    part = args.history.with_suffix(".part")
    part.write_text(json.dumps(history, indent=1), encoding="utf-8")
    os.replace(part, args.history)
    (args.results / "suspects.json").write_text(json.dumps(found, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Compared with {len(history['builds']) - 1} earlier builds: {len(found)} suspicious")
    for one in found:
        print(f"  {one['text']}  {one['test']} {one['device']}".rstrip())
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
