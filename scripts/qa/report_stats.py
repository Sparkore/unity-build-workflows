"""The figures of a QA run at a glance: how stable the game was, how it ran, what it needs, on which devices. Used by post_results_discord.py.

Everything comes from what qa.py (Core) leaves in the results: suite.json, device.json (memory and heat every 30 s) and crash-*.txt of each
plan. usual.json of find_suspects.py adds what the last builds had.
"""
import json
import re
from pathlib import Path

MIN_FRAMES = 300   # as in find_suspects.py: a test of a few seconds says nothing about the frame rate
LABEL = 18   # characters of a table's first column: with three devices a row then fits on a phone (about 36)
CAUSES = (r"Fatal signal \d+ \(\w+\)", r"signal \d+ \(\w+\)", r"^.*?\b((?:java|android|kotlin)\.[\w.]+(?:Exception|Error)\b.*)$")


def read(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def duration(seconds):
    seconds = round(seconds or 0)
    return f"{seconds // 60}m {seconds % 60:02}s" if seconds >= 60 else f"{seconds}s"


def is_emulator(serial):
    """An emulator is reached over this PC's own network, or has a serial of its own kind."""
    return str(serial).startswith(("127.0.0.1:", "localhost:", "emulator-"))


def crash_cause(folder):
    """What Android wrote down when the game died, in one line; '' when nothing."""
    for path in sorted(folder.glob("crash-*.txt")):
        text = path.read_text(encoding="utf-8", errors="replace")
        for pattern in CAUSES:
            match = re.search(pattern, text, re.M)
            if match:
                return match[match.lastindex or 0].strip()[:160]
    return ""


def samples_of(plan, folder):
    samples = read(folder / plan["name"] / "device.json", []) if folder else []
    return samples if isinstance(samples, list) else []


def stability(suite):
    """How often the game was started and how long it was played, and what went wrong with it as an app."""
    problems = [problem for plan in suite["plans"] for problem in plan["problems"]]
    cases = [case for plan in suite["plans"] for case in plan["cases"]]
    died = sum("the game died" in problem for problem in problems)
    return {
        "launches": sum(len({case.get("launch", 0) for case in plan["cases"]} | {int(match[1]) for match in (re.match(r"Launch (\d+)\b", problem) for problem in plan["problems"]) if match}) for plan in suite["plans"]),
        "seconds": sum(case.get("seconds") or 0 for case in cases),
        "crashes": max(died, sum(case["result"] == "Died" for case in cases)),
        "anrs": sum(problem.startswith("ANR") for problem in problems),
        "hangs": sum("no sign of life" in problem for problem in problems),
        "errors": sum(error.get("count", 1) for case in cases for error in case.get("errors") or []),
        "known": sum(error.get("count", 1) for case in cases for error in case.get("allowedErrors") or []),
    }


def speed(plans):
    """Frame rate over the tests that are long enough; the start of the game is loading and not play. A test with figures of its own
    (metrics) overloads the device on purpose: it is in the table of the tiers."""
    tests = [(case["id"], case["performance"]) for plan in plans for case in plan["cases"]
             if case["id"] != "start" and not case.get("metrics") and (case.get("performance") or {}).get("frames", 0) >= MIN_FRAMES and case["performance"].get("averageFps")]
    if not tests:
        return {}
    slowest = min(tests, key=lambda test: test[1]["averageFps"])
    return {"fps": sum(one["averageFps"] for _, one in tests) / len(tests), "lowest": slowest[1]["averageFps"], "lowest_test": slowest[0],
            "p95": max(one.get("p95FrameMs") or 0 for _, one in tests), "hitches": sum(one.get("hitches") or 0 for _, one in tests),
            "worst": max(one.get("worstFrameMs") or 0 for _, one in tests)}


def resources(suite, build, folder):
    starts = [case for plan in suite["plans"] for case in plan["cases"] if case["id"] == "start" and case["result"] == "Pass"]
    samples = [sample for plan in suite["plans"] for sample in samples_of(plan, folder)]
    return {"memory": max((sample.get("pssMb") or 0 for sample in samples), default=0),
            "unity": max(((case.get("performance") or {}).get("memoryEndMb") or 0 for plan in suite["plans"] for case in plan["cases"]), default=0),
            "load": max((case.get("seconds") or 0 for case in starts if not case.get("launch")), default=0),
            "reload": max((case.get("seconds") or 0 for case in starts if case.get("launch")), default=0), "size": build.get("sizeMb") or 0}


def tier_table(suite, folder, say):
    """The plans that every device played, side by side: a row for each figure, a column for each device. '' when there are none.
    Narrow enough for a phone, where Discord breaks a longer line and the columns with it. A name "Group: figure" goes under its group."""
    plans = [plan for plan in suite["plans"] if plan.get("each") and plan["cases"]]
    order = {"high": 0, "mid": 1, "low": 2}
    devices = {}
    for plan in plans:
        devices.setdefault(plan["device"], []).append(plan)
    columns = sorted(devices.items(), key=lambda one: order.get(one[1][0].get("tier"), 3))[:4]
    if not columns:
        return ""
    names = suite.get("metrics") if isinstance(suite.get("metrics"), dict) else {}   # what people read, from the project's qa.json
    found = [{name: value for plan in own for case in plan["cases"] for name, value in (case.get("metrics") or {}).items()} for _, own in columns]
    rows = [(names.get(name, name), [f"{one[name]:.0f}" if name in one else "-" for one in found])
            for name in dict.fromkeys([*(name for name in names if any(name in one for one in found)), *(name for one in found for name in one)])]
    normal = [speed(own) for _, own in columns]   # the tests that do not overload the device
    if any(normal):
        rows[:0] = [(f"{say['play']}: FPS", [f"{one['fps']:.0f}" if one else "-" for one in normal]), (f"{say['play']}: {say['play_hitches']}", [str(one["hitches"]) if one else "-" for one in normal])]
    samples = [[sample for plan in own for sample in samples_of(plan, folder)] for _, own in columns]
    emulators = {device["name"] for device in suite["devices"] if is_emulator(device.get("serial"))}
    starts = [[case.get("seconds") or 0 for plan in own for case in plan["cases"] if case["id"] == "start" and not case.get("launch")] for _, own in columns]
    rows.append((f"{say['device']}: {say['load_s']}", [f"{max(one):.0f}" if one else "-" for one in starts]))
    rows.append((f"{say['device']}: {say['memory_mb']}", [f"{max(sample.get('pssMb') or 0 for sample in one)}" if one else "-" for one in samples]))
    rows.append((f"{say['device']}: {say['heat_c']}", [f"{max(sample.get('temperature') or 0 for sample in one):.0f}" if one and name not in emulators else "-" for (name, _), one in zip(columns, samples)]))
    heads = [(own[0].get("tier") or name.split(" · ")[0])[:6].upper() for name, own in columns]
    column = max(5, 1 + max(len(text) for text in [*heads, *(value for _, values in rows for value in values)]))
    lines, group = [" " * LABEL + "".join(f"{head:>{column}}" for head in heads)], ""
    for name, values in rows:
        above, _, label = name.rpartition(": ")
        if above != group:
            lines += [above] if above else []
            group = above
        label = f" {label}" if above else label
        if len(label) > LABEL:   # a long name has a line of its own
            lines.append(label)
            label = ""
        lines.append(f"{label:<{LABEL}}" + "".join(f"{value:>{column}}" for value in values))
    stand_ins = [head for head, (name, _) in zip(heads, columns) if name in emulators]
    return "```\n" + "\n".join(lines) + "\n```" + (say["tier_note"].format(names=", ".join(stand_ins)) if stand_ins else "")


def fields(suite, build, folder, say, brief=False):
    """The embed fields: three short columns, then the tests and the devices. brief: for Discord, which is read on phones. What is fine takes
    one line, and nothing is said twice: with a table of the tiers an average over all devices says little."""
    if not any(plan["cases"] for plan in suite["plans"]):
        return []
    usual = read(folder / "usual.json", {}) if folder else {}
    table = tier_table(suite, folder, say)
    in_table = brief and bool(table)

    def than(metric, text="{:.0f}", word="usual"):
        return f" ({say[word]} {text.format(usual[metric])})" if usual.get(metric) else ""

    safe = stability(suite)
    lines = [f"{'🔴' if safe[name] else '🟢'} {say[name]}: **{safe[name]}**" for name in ("crashes", "anrs", "hangs")]
    lines += [f"{'🟠' if safe['errors'] else '🟢'} {say['game_errors']}: **{safe['errors']}**" + (f" (+{safe['known']} {say['known']})" if safe["known"] else ""),
              say["played"].format(launches=safe["launches"], time=duration(safe["seconds"]))]
    if brief and not any(safe[name] for name in ("crashes", "anrs", "hangs", "errors")):
        lines = [f"🟢 {say['stable']}" + (f" (+{safe['known']} {say['known']})" if safe["known"] else ""), lines[-1]]
    found = [{"name": f"🛡️ {say['stability']}", "value": "\n".join(lines), "inline": True}]

    fast = speed(suite["plans"])
    if fast and not in_table:
        lines = [f"**{fast['fps']:.0f} FPS** {say['average']}{than('fps')}", f"{say['lowest']}: **{fast['lowest']:.0f} FPS** `{fast['lowest_test']}`",
                 f"{say['p95']}: **{fast['p95']:.0f} ms**", f"{say['hitches']}: **{fast['hitches']}**{than('hitches')}", f"{say['worst']}: **{fast['worst'] / 1000:.1f} s**"]
        found.append({"name": f"🎮 {say['performance']}", "value": "\n".join(lines), "inline": True})

    needs = resources(suite, build, folder)
    lines = [f"{say['memory']}: **{needs['memory']} MB**" if needs["memory"] and not in_table else "", f"{say['unity']}: **{needs['unity']} MB**{than('memory')}" if needs["unity"] else "",
             f"{say['load']}: **{needs['load']:.0f} s**{than('load')}" if needs["load"] and not in_table else "", f"{say['reload']}: **{needs['reload']:.0f} s**" if needs["reload"] else "",
             f"{say['size']}: **{needs['size']:g} MB**{than('size', word='before')}" if needs["size"] else ""]
    if any(lines):
        found.append({"name": f"💾 {say['resources']}", "value": "\n".join(filter(None, lines)), "inline": True})

    if table:
        found.append({"name": f"📊 {say['tiers']}", "value": table[:1024], "inline": False})

    tests, fine = [], []
    for plan in suite["plans"]:
        cases = plan["cases"]
        if brief and plan["passed"]:
            fine.append(f"{plan['name']} {sum(case['result'] == 'Pass' for case in cases)}/{len(cases)}")
            continue
        tests.append(f"{'✅' if plan['passed'] else '❌'} {plan['name']} {sum(case['result'] == 'Pass' for case in cases)}/{len(cases)}" + (f" · {duration(plan['seconds'])}" if plan.get("seconds") else ""))
    if fine:
        tests.append(f"✅ {' · '.join(fine)}")
    found.append({"name": f"🧪 {say['tests']}", "value": "\n".join(tests)[:1000], "inline": False})

    devices, all_emulators = [], True
    for device in {one["name"]: one for one in suite["devices"]}.values():
        plans = [plan for plan in suite["plans"] if plan["device"] == device["name"]]
        emulator, fast = is_emulator(device.get("serial")), speed(plans)
        all_emulators = all_emulators and emulator
        samples = [sample for plan in plans for sample in samples_of(plan, folder)]
        heat = 0 if emulator else max((sample.get("temperature") or 0 for sample in samples), default=0)
        facts = [f"{fast['fps']:.0f} FPS" if fast else "", f"{max(sample.get('pssMb') or 0 for sample in samples)} MB" if samples else "", f"{heat:.0f} °C" if heat else ""]
        devices.append(f"{'🖥️ ' + say['emulator'] if emulator else '📱'} {device['name']}" + ("" if in_table else f": {' · '.join(filter(None, facts)) or '-'}"))
    if devices:
        note = f"\n*{say['emulator_note']}*" if all_emulators else ""
        found.append({"name": f"📱 {say['devices']}", "value": "\n".join(devices)[:850] + note, "inline": False})
    return found
