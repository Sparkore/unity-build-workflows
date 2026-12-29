#!/usr/bin/env python3
"""Posts a suite's results to Discord. Nothing failed: one report as an answer to CI's message about the build. Something failed: a thread
with the build, the same report, then one message for each failure: what happened in plain words, one picture, and a link to the rest.
The report has everything to judge a build by without opening a link: stability, frame rate, memory, tests, devices (report_stats.py).

  post_results_discord.py --results qa-out/<run> --build build.json --config .github/discord.json --title Development --run-url https://...

Environment:
  DISCORD_WEBHOOK_URL   webhook of the build channel
  DISCORD_THREAD_ID     optional: the thread to use when a thread of its own cannot be made
  DISCORD_BOT_TOKEN     optional: a bot of the server (Create Public Threads, Send Messages in Threads, Read Message History)
  DISCORD_QA_CHANNEL    optional, with the bot: ID of another channel for the threads. The bot makes its own webhook there (Manage Webhooks)

Discord lets a webhook make threads in forum channels only. In a text channel the bot makes the thread, and forwards the message in
which CI announced the build (found by --run-url); the webhook posts everything else. Without the bot the build is posted again.
A thread means that somebody has to look; "qa": {"report": "always"} in the config makes one for every build.
A suite can have its own rule: "suites": {"balance": {"report": "always", "who": ["gd"]}} brings a thread every time and calls these people.
Discord cannot fold a message, so whatever is only sometimes needed (every picture, the logs, what passed, how each device ran) is a link to
Google Drive (upload_results_drive.py). Without Drive the log is attached to the failure.
Tables and notes that the tests leave in their plan's folder (*.csv, *-summary.txt) come right after the summary.
suspects.json of find_suspects.py, when it is there, is shown in the report, and its owners are called.
--config: the tone of the messages and who is called when a test fails (scripts/common/discord_voice.py).
The summary also goes to the run's page on GitHub (GITHUB_STEP_SUMMARY). No artifact and no cache is used.
--dry-run prints the messages. Only the Python standard library is used.
"""
import argparse, base64, json, mimetypes, os, re, sys, time, urllib.error, urllib.parse, urllib.request, uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "common"))
from discord_voice import Voice, mentions  # noqa: E402
from report_stats import crash_cause, fields as stats_fields  # noqa: E402
from report_words import explain, reasons, words  # noqa: E402

API = "https://discord.com/api/v10"
GREEN, RED, YELLOW, GREY = 0x2A9D5B, 0xDD3333, 0xF2A900, 0x808890
FILES_PER_MESSAGE, MAX_FILE, MOST_FAILURES, MOST_ODD = 10, 9 << 20, 8, 6
ICONS = {"Pass": "✅", "NotRun": "⏭️"}
FORUMS = (15, 16)


class DiscordError(Exception):
    def __init__(self, status, text):
        super().__init__(f"Discord answered {status}: {text[:300]}")
        self.status = status


def cut(text, length):
    text = str(text or "").strip()
    return text if len(text) <= length else text[:length - 1] + "…"


def duration(seconds):
    seconds = round(seconds or 0)
    return f"{seconds // 60}m {seconds % 60:02}s" if seconds >= 60 else f"{seconds}s"


def send(method, url, payload=None, files=(), token=None):
    """One request; waits when Discord says that it is too fast. files: (name, bytes)."""
    headers = {"User-Agent": "DiscordBot (https://github.com/Sparkore/unity-build-workflows, 1)"}
    if token:
        headers["Authorization"] = f"Bot {token}"
    body = None
    if files:
        boundary = uuid.uuid4().hex
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        parts = [(f'name="payload_json"', "application/json", json.dumps(payload).encode())]
        parts += [(f'name="files[{index}]"; filename="{name}"', mimetypes.guess_type(name)[0] or "application/octet-stream", data) for index, (name, data) in enumerate(files)]
        body = b"".join(f"--{boundary}\r\nContent-Disposition: form-data; {field}\r\nContent-Type: {kind}\r\n\r\n".encode() + data + b"\r\n" for field, kind, data in parts) + f"--{boundary}--\r\n".encode()
    elif payload is not None:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload).encode()
    for attempt in range(6):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, body, headers, method=method), timeout=120) as answer:
                text = answer.read()
                return json.loads(text) if text else {}
        except urllib.error.HTTPError as error:
            text = error.read().decode("utf-8", "replace")
            if error.code == 429 or error.code >= 500:
                try:
                    pause = float(json.loads(text).get("retry_after", 2))
                except ValueError:
                    pause = 2 ** attempt
                time.sleep(min(pause, 60) + .5)
                continue
            raise DiscordError(error.code, text)
        except urllib.error.URLError as error:
            if attempt == 5:
                raise DiscordError(0, str(error.reason))
            time.sleep(2 ** attempt)
    raise DiscordError(429, "still too many requests")


def picture(user):
    """The user's avatar as Discord takes it for a webhook, or None."""
    try:
        with urllib.request.urlopen(urllib.request.Request(f"https://cdn.discordapp.com/avatars/{user['id']}/{user['avatar']}.png?size=256", headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as answer:
            return "data:image/png;base64," + base64.b64encode(answer.read()).decode()
    except (KeyError, OSError):
        return None


class Thread:
    """Where the messages go. Opened with the first message."""

    def __init__(self, webhook, token, fallback, dry, channel=""):
        self.webhook, self.token, self.fallback, self.dry, self.channel, self.id = webhook, token, fallback, dry, channel, None
        self.build_channel, self.fallback_place = None, ""

    def open(self, name, first, run_url, number=""):
        name = cut(name, 100)
        first.setdefault("allowed_mentions", {"parse": []})
        if self.dry:
            print(f"### thread: {name}")
            return self.post(first)
        if self.token and self.channel:
            try:
                self.move_to_channel()
            except DiscordError as error:
                print(f"::warning title=QA channel not used::The bot needs View Channel and Manage Webhooks in DISCORD_QA_CHANNEL. {error}")
                if not self.webhook:
                    raise
        if self.token:
            try:
                return self.open_with_bot(name, first, run_url, number)
            except DiscordError as error:
                print(f"::warning::The bot could not open the thread, trying the webhook. {error}")
        try:
            self.id = send("POST", self.address(), dict(first, thread_name=name))["channel_id"]
        except DiscordError as error:
            if error.status != 400:
                raise
            # A text channel: only a bot can make threads there.
            print(f"::warning title=No thread of its own::This Discord channel is not a forum, so a webhook cannot make a thread. Set the DISCORD_BOT_TOKEN secret. Posting to "
                  f"{'thread ' + self.fallback if self.fallback else 'the channel'} instead.")
            self.id = self.fallback or None
            self.post(dict(first, content=f"## {name}"))

    def move_to_channel(self):
        """A webhook posts in its own channel only, so the QA channel gets one, with the bot's name and picture. The next runs use it again."""
        me = send("GET", f"{API}/users/@me", token=self.token)
        address = f"{API}/channels/{self.channel}/webhooks"
        own = next((hook for hook in send("GET", address, token=self.token) if hook.get("token") and (hook.get("user") or {}).get("id") == me["id"]), None)
        own = own or send("POST", address, {"name": me["username"], "avatar": picture(me)}, token=self.token)
        if self.webhook:
            self.build_channel = send("GET", self.webhook)["channel_id"]
        self.webhook = f"{API}/webhooks/{own['id']}/{own['token']}"
        self.fallback_place, self.fallback = self.fallback, ""   # that thread is in the build channel: searched, not posted to

    def open_with_bot(self, name, first, run_url, number=""):
        channel = send("GET", self.webhook)["channel_id"]
        is_forum = send("GET", f"{API}/channels/{channel}", token=self.token)["type"] in FORUMS
        start = {"name": name, "auto_archive_duration": 10080}
        start.update({"message": first} if is_forum else {"type": 11})
        self.id = send("POST", f"{API}/channels/{channel}/threads", start, token=self.token)["id"]
        place, message = self.find_build_message(channel, run_url, number)
        if message:
            send("POST", f"{API}/channels/{self.id}/messages", {"message_reference": {"type": 1, "message_id": message, "channel_id": place, "fail_if_not_exists": False}}, token=self.token)
        elif not is_forum:
            self.post(first)

    def find_build_message(self, channel, run_url, number=""):
        """The message of CI about this build: the newest that links to the run, else (a build that is played again) the newest of run #number."""
        found = []
        for place in dict.fromkeys(filter(None, (self.fallback_place or self.fallback, self.build_channel, channel))):
            try:
                found += [(place, message["id"], json.dumps(message.get("embeds", []))) for message in send("GET", f"{API}/channels/{place}/messages?limit=50", token=self.token)]
            except DiscordError as error:
                print(f"The bot cannot read channel {place}: {error}")
        for mark in filter(None, (run_url, number and f"[#{number}](")):
            for place, message, text in found:
                if mark in text:
                    return place, message
        return None, None

    def answer_build(self, payload, run_url, number):
        """The report of a run without failures: an answer to CI's message about the build, where people take the build from. Without the
        bot or the message it goes to the thread of the builds."""
        payload.setdefault("allowed_mentions", {"parse": []})
        if self.dry:
            print("### answer to the build's message")
            return self.post(payload)
        if not self.webhook:
            raise DiscordError(0, "DISCORD_WEBHOOK_URL is not set, so the build's message cannot be found")
        self.id = self.fallback or None
        if self.token:
            try:
                self.build_channel = send("GET", self.webhook)["channel_id"]
                place, message = self.find_build_message("", run_url, number)
                if message:
                    return send("POST", f"{API}/channels/{place}/messages", dict(payload, message_reference={"message_id": message, "channel_id": place, "fail_if_not_exists": False}), token=self.token)
                print("CI's message about this build was not found, the report goes to the thread of the builds")
            except DiscordError as error:
                print(f"::warning title=QA report is not an answer::The bot needs Send Messages (in Threads) and Read Message History in the build channel. {error}")
        self.post(payload)

    def address(self):
        query = {"wait": "true"}
        if self.id:
            query["thread_id"] = self.id
        return f"{self.webhook.split('?')[0]}?{urllib.parse.urlencode(query)}"

    def post(self, payload, files=()):
        payload.setdefault("allowed_mentions", {"parse": []})   # logs and commit texts can contain an @
        if self.dry:
            print(json.dumps(payload, indent=1, ensure_ascii=False), [f"{name} {len(data) >> 10} KB" for name, data in files])
            return
        send("POST", self.address(), payload, files)


def build_message(build, title, commit, run_url):
    links = [f"[Install page]({build['testers']})" if build.get("testers") else "", f"[APK, about 1 hour]({build['download']})" if build.get("download") else "", f"[CI run]({run_url})" if run_url else ""]
    embed = {"title": f"📦 {title} · {build.get('version', '?')} ({build.get('build', '?')})", "color": GREY, "description": cut(commit, 500),
             "fields": [{"name": "Build", "value": cut(" · ".join(filter(None, links)), 1024) or "-"}]}
    if build.get("sizeMb"):
        embed["footer"] = {"text": f"{build['sizeMb']} MB"}
    return {"embeds": [embed]}


def error_text(case):
    """What a failed test says, for the rules of discord.json: its message, then the errors with their first lines of stack."""
    errors = [f"{error.get('type', '')} {error.get('message', '')}\n" + "\n".join((error.get("stack") or "").splitlines()[:8]) for error in case.get("errors") or []]
    return "\n".join([case.get("message") or "", *errors])


def failed_topics(suite):
    """(id, text of the error) of the tests that did not pass; a plan that broke off counts with its name."""
    topics = [(plan["name"], "\n".join(plan["problems"])) for plan in suite["plans"] if plan["problems"]]
    topics += [(case["id"], error_text(case)) for plan in suite["plans"] for case in plan["cases"] if case["result"] != "Pass"]
    return topics or ([] if suite["passed"] else ["qa"])


def event_of(suite):
    """Which kind of line fits the result, the worst thing first."""
    results = {case["result"] for plan in suite["plans"] for case in plan["cases"]}
    problems = " ".join(problem for plan in suite["plans"] for problem in plan["problems"])
    if suite["passed"]:
        return "suspect" if suite.get("suspects") else "pass"
    if not suite["devices"]:
        return "no_device"
    if "Died" in results or "the game died" in problems:
        return "crash"
    if "Timeout" in results or "no sign of life" in problems:
        return "timeout"
    return "fail"


def steps_of(case):
    """(second, name) of the steps a test went through, from the lines "12.3 == name" of its log."""
    return [(match[1], match[2]) for match in (re.match(r"([\d.]+) == (.+)", line) for line in case.get("log") or []) if match]


def first_line(text, length):
    return cut((text or "").strip().split("\n")[0], length)


def failed_picture(case, folder):
    """The picture taken when the test failed, as a file."""
    for name in reversed(case.get("screenshots") or []):
        path = folder / Path(name).name
        if path.is_file() and path.stat().st_size <= MAX_FILE:
            return [(path.name, path.read_bytes())]
    return []


def tables_of(folder):
    """(text, files) of what the tests of a plan left for people: the text of *-summary.txt, and the tables and notes themselves. A workbook
    (*.xlsx, made by the project's qa-report.py) has the tables in it: then they are not listed one by one."""
    text = "\n\n".join(path.read_text(encoding="utf-8-sig", errors="replace").strip() for path in sorted(folder.glob("*-summary.txt")))
    return text, [*(sorted(folder.glob("*.xlsx")) or sorted(folder.glob("*.csv"))), *sorted(folder.glob("*-findings.txt"))]


def table_messages(plan, folder, is_kept=False):
    """What the tests of a plan say about their tables, and the tables themselves unless Drive has them (as Sheets): then a link to its workbook."""
    text, paths = tables_of(folder)
    text = "\n\n".join(filter(None, [text, *(f"📄 [{name}]({link})" for name, link in drive_sheets(folder.parent, plan["name"]).items())]))
    paths = [] if is_kept else paths
    files = [(path.name, path.read_bytes()) for path in paths if 0 < path.stat().st_size <= MAX_FILE]
    if text or files:
        yield {"embeds": [{"title": cut(f"📊 {plan['name']}", 200), "color": GREY, "description": cut(text, 4000) or "Tables"}]}, files[:FILES_PER_MESSAGE]
    for start in range(FILES_PER_MESSAGE, len(files), FILES_PER_MESSAGE):
        yield {"content": f"`{plan['name']}`, more tables"}, files[start:start + FILES_PER_MESSAGE]


def drive_link(folder, case=None):
    """The run's folder in Google Drive, or that of one failed test ("plan/test"); '' when there is none (upload_results_drive.py)."""
    try:
        kept = json.loads((folder / "drive.json").read_text(encoding="utf-8"))
        return kept["url"] if case is None else kept.get("cases", {}).get(case, "")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def drive_sheets(folder, plan):
    """{name: link} of the workbooks of a plan in Google Drive."""
    try:
        return dict(json.loads((folder / "drive.json").read_text(encoding="utf-8"))["sheets"][plan])
    except (OSError, ValueError, KeyError, TypeError):
        return {}


CONTENT = re.compile(r"\[RemoteContent\] \w+: env '(\w*)'.*?assets (\S*) \((\w*), loaded (\w+)\), data (\S*) \(blueprints [^,]*, (\w*), loaded (\w+)\)")


LIVE_SHEET = "Loading all blueprints from GoogleDrive source"   # Core's BlueprintReaderManager


def content_of(suite, folder, say):
    """Which assets and data the game played with, as it logged at its start: a staging build takes what the hub serves, not what it was built with."""
    found = []
    for plan in suite["plans"] if folder else ():
        try:
            text = (folder / plan["name"] / "logcat.txt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # A development build reads the live sheet over whatever data it has.
        live = "Google Sheet" if LIVE_SHEET in text else ""
        for _, assets, _, _, data, _, _ in CONTENT.findall(text):
            assets, data = (say["built_in"] if version in ("", "embedded") else version for version in (assets, data))
            found.append(f"{say['assets']} {assets}, {say['data']} {live or data}")
    return " / ".join(dict.fromkeys(found))


def device_fields(suite, folder):
    """One field per device: which plans it played, how long each took, and how the game ran there."""
    fields = []
    for name in dict.fromkeys(device["name"] for device in suite["devices"]):
        plans = [plan for plan in suite["plans"] if plan["device"] == name]
        speeds = [case["performance"] for plan in plans for case in plan["cases"] if (case.get("performance") or {}).get("frames")]
        samples = []
        for plan in plans if folder else ():
            try:
                samples += json.loads((folder / plan["name"] / "device.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        frames = sum(speed["frames"] for speed in speeds)
        facts = [f"busy {duration(sum(plan.get('seconds') or 0 for plan in plans))}" if any(plan.get("seconds") for plan in plans) else "",
                 f"{frames / sum(speed['frames'] / max(speed.get('averageFps', 0), .1) for speed in speeds):.0f} FPS" if frames else "",
                 f"up to {max(sample['pssMb'] for sample in samples)} MB" if samples else "",
                 f"{max(sample['temperature'] for sample in samples):.0f} °C" if samples else ""]
        played = [f"{'✅' if plan['passed'] else '❌'} {plan['name']}" + (f" {duration(plan['seconds'])}" if plan.get("seconds") else "") for plan in plans]
        fields.append({"name": cut(f"📱 {name}", 80), "value": cut(" · ".join(played) or "played nothing", 250) + "\n" + " · ".join(filter(None, facts))})
    return fields[:5]


def summary_message(suite, run_url, voice=None, logins=(), seed=0, folder=None, build=None):
    """Everything about the run, for its page on GitHub and the report in Drive: what broke and where; what is odd; what is fine, and who played what."""
    voice = voice or Voice()
    suspects = suite.get("suspects") or []
    look, passed_names, warnings = [], [], {}
    cases = [(plan, case) for plan in suite["plans"] for case in plan["cases"]]
    passed = sum(case["result"] == "Pass" for _, case in cases)

    def team(topic):
        text, _ = mentions(voice.who([topic]))
        return f" → {text}" if text else ""

    look += [f"🔎 **{one['text']}**" + (f" in `{one['test']}`" if one["test"] else "") + team(one["metric"]) for one in suspects]
    look += [f"⚠️ {cut(problem, 200)}" for problem in suite["problems"]]
    for plan in suite["plans"]:
        look += [f"⚠️ **{plan['name']}**: {cut(problem, 200)}" for problem in plan["problems"]]
        for case in plan["cases"]:
            for warning in case.get("warnings") or []:
                warnings.setdefault(warning, []).append(case["id"])
            if case["result"] == "Pass":
                if case["id"] != "start":   # every launch has one; it counts, but says nothing
                    passed_names.append(f"`{case['id']}` {duration(case.get('seconds'))}")
                continue
            look.append(f"{ICONS.get(case['result'], '❌')} **{case['id']}** · {first_line(case.get('title'), 100) or case['result']}{team((case['id'], error_text(case)))}")
            look.append(f"> {first_line(case.get('message'), 240) or case['result']}")
            source = next(filter(None, (re.search(r"Assets/[^\s:()]+\.cs:\d+", error.get("stack") or "") for error in case.get("errors") or [])), None)
            if source:
                look.append(f"> `{source[0]}`")
            if case["result"] != "NotRun" and case.get("step"):
                look.append(f"> at step {len(steps_of(case)) or '?'}, *{cut(case['step'], 100)}*, after {duration(case.get('seconds'))} on {plan['device']}")
    # Each part has its own limit: a long list of failures must not hide who played, and a message has 6000 characters.
    parts = [cut("\n".join(look), 2400)]
    if warnings:
        parts.append(cut("**🟡 Passed, but odd**\n" + "\n".join(f"• {cut(text, 160)}" + (f" ×{len(ids)}" if len(ids) > 1 else "") + f" ({', '.join(f'`{one}`' for one in dict.fromkeys(ids))})" for text, ids in warnings.items()), 700))
    if passed_names:
        parts.append(cut("**✅ Passed**\n" + " · ".join(passed_names), 800))
    stats = stats_fields(suite, build or {}, folder, words("en"))
    embed = {"title": f"{'❌ FAIL' if not suite['passed'] else '⚠️ SUSPICIOUS' if suspects else '✅ PASS'} · QA {suite['suite']} · {passed}/{len(cases)}", "color": RED if not suite["passed"] else YELLOW if suspects else GREEN,
             "description": "\n\n".join(filter(None, parts)),
             "fields": [{"name": "Time", "value": duration(suite["seconds"]), "inline": True}, *(field for field in stats if field["inline"] or field["value"].startswith("```")), *(device_fields(suite, folder) or [{"name": "Devices", "value": "none", "inline": True}])]}
    if folder and drive_link(folder):
        embed["fields"].insert(1, {"name": "Kept in", "value": f"[Google Drive]({drive_link(folder)})", "inline": True})
    if run_url:
        embed["url"] = run_url
    topics = [*failed_topics(suite), *(one["metric"] for one in suspects)]
    called, allowed = mentions(dict.fromkeys([*(voice.who(topics, logins) if topics else []), *voice.readers(suite["suite"])]))
    return {"content": " ".join(filter(None, [voice.line(event_of(suite), seed), called])), "embeds": [embed], "allowed_mentions": allowed}


def failures_of(suite):
    """(plan, test) of what broke, without the tests that only could not start because of it."""
    return [(plan, case) for plan in suite["plans"] for case in plan["cases"] if case["result"] not in ("Pass", "NotRun")]


def problems_of(plan):
    """What went wrong around the tests, without the crash that a test already tells about."""
    return [problem for problem in plan["problems"] if "the game died" not in problem or not any(case["result"] == "Died" for case in plan["cases"])]


def source_of(case):
    """The project's own line that threw, or ''."""
    found = (re.search(r"Assets/[^\s:()]+\.cs:\d+", error.get("stack") or "") for error in case.get("errors") or [])
    return next((match[0] for match in found if match), "")


def odd_lines(suite, language):
    """What a passed test warns of, a line for each test: which one, or which tier when every device plays it, and what it saw."""
    lines = []
    for plan in sorted(suite["plans"], key=lambda one: ("high", "mid", "low").index(one["tier"]) if one.get("tier") in ("high", "mid", "low") else 3):
        for case in plan["cases"]:
            if case["result"] == "Pass" and case.get("warnings"):
                saw = list(dict.fromkeys(cut(explain(warning, language), 160) for warning in case["warnings"]))
                who = f"**{(plan.get('tier') or plan['device']).upper()}**: " if plan.get("each") else ""
                lines.append(f"• {who}{cut(' · '.join(saw[:3]), 300)}" + (f" (+{len(saw) - 3})" if len(saw) > 3 else "") + f" (`{case['id']}`)")
    return list(dict.fromkeys(lines))


def brief_message(suite, run_url, voice=None, logins=(), seed=0, folder=None, build=None, kind="", commit=""):
    """The report on Discord: how many passed, each failure in a sentence and who is called, then the figures, and where the rest is."""
    voice = voice or Voice()
    say, suspects, lines = words(voice.language), suite.get("suspects") or [], []
    cases = [case for plan in suite["plans"] for case in plan["cases"]]
    failures = failures_of(suite)

    def team(topic):
        text, _ = mentions(voice.who([topic]))
        return f" → {text}" if text else ""

    lines += [f"⚠️ {cut(problem, 200)}" for problem in suite["problems"]]
    for plan in suite["plans"]:
        lines += [f"⚠️ **{plan['name']}**: {cut(explain(problem, voice.language), 200)}" for problem in problems_of(plan)]
        cause = crash_cause(folder / plan["name"]) if folder else ""
        lines += [f"> `{cut(cause, 160).replace('`', chr(39))}`"] if cause else []
    for number, (_, case) in enumerate(failures[:MOST_FAILURES], 1):
        lines.append(f"**{number}. `{case['id']}`**{team((case['id'], error_text(case)))}\n{cut(' '.join(reasons(case.get('message'), voice.language, 2)) or case['result'], 300)}")
    if len(failures) > MOST_FAILURES:
        lines.append(say["more"].format(count=len(failures) - MOST_FAILURES))
    not_run = {}
    for case in cases:
        if case["result"] == "NotRun":
            not_run.setdefault(explain(case.get("message"), voice.language), []).append(f"`{case['id']}`")
    lines += [f"⏭️ **{say['not_run']}:** {cut(', '.join(ids), 300)}\n{cut(why, 240)}" for why, ids in not_run.items()]
    lines += [f"🔎 **{one['text']}**" + (f" (`{one['test']}`)" if one["test"] else "") + team(one["metric"]) for one in suspects]
    odd = odd_lines(suite, voice.language)
    if odd:
        lines.append(f"🟡 **{say['odd']}**\n" + "\n".join(odd[:MOST_ODD]) + (f"\n… +{len(odd) - MOST_ODD}" if len(odd) > MOST_ODD else ""))
    drive = drive_link(folder) if folder else ""
    links = [f"[📁 {say['all']}]({drive})" if drive else "", f"[{say['ci']}]({run_url})" if run_url else ""]

    passed = say["passed"].format(passed=sum(case["result"] == "Pass" for case in cases), total=len(cases))
    broken = say["failures"].format(count=len(failures) + sum(len(problems_of(plan)) for plan in suite["plans"]) + len(suite["problems"]))
    title = f"{'❌' if not suite['passed'] else '⚠️' if suspects else '✅'} QA {suite['suite']} · {passed}" + (f" · {broken}" if not suite["passed"] else f" · {say['suspicious']}" if suspects else "")
    embed = {"title": cut(title, 250), "color": RED if not suite["passed"] else YELLOW if suspects else GREEN,
             "footer": {"text": f"QA {duration(suite['seconds'])}"}}
    embed["fields"] = stats_fields(suite, build or {}, folder, say, brief=True)
    name = " ".join(filter(None, [kind, (build or {}).get("version"), f"({build['build']})" if (build or {}).get("build") else ""]))
    content = content_of(suite, folder, say)
    facts = "\n".join(filter(None, [f"**{name}**" if name else "", cut(commit, 300), f"{say['content']}: {content}" if content else ""]))
    if facts:
        embed["fields"].append({"name": f"📦 {say['build']}", "value": cut(facts, 700)})
    # A message has 6000 characters: the figures stay, a long list of failures is cut (each has its own message as well).
    room = 5900 - len(json.dumps([embed, links], ensure_ascii=False))
    embed["description"] = "\n\n".join(filter(None, [cut("\n\n".join(lines), min(room, 3400)), " · ".join(filter(None, links))]))
    topics = [*failed_topics(suite), *(one["metric"] for one in suspects)] if not suite["passed"] or suspects else []
    called, allowed = mentions(dict.fromkeys([*(voice.who(topics, logins) if topics else []), *voice.readers(suite["suite"])]))
    return {"content": " ".join(filter(None, [voice.line(event_of(suite), seed), called])), "embeds": [embed], "allowed_mentions": allowed}


def log_of(case):
    """The log of a test with its errors, as a text file."""
    text = "\n".join(case.get("log") or [])
    for heading, errors in (("ERRORS", case.get("errors")), ("KNOWN ERRORS", case.get("allowedErrors"))):
        for error in errors or []:
            text += f"\n\n=== {heading}: {error['type']} x{error['count']}{' (' + error['allowed'] + ')' if error.get('allowed') else ''}\n{error['message']}\n{error['stack']}"
    return text.encode("utf-8")[:MAX_FILE]


def failure_message(number, plan, case, folder, language="en", link=""):
    """One failure: what happened, what the bot was doing, the picture of that moment. (payload, files)"""
    say = words(language)
    steps = [name for _, name in steps_of(case)]
    doing = case.get("step") or (steps[-1] if steps else "")
    lines = ["\n".join(f"**{line}**" if "**" not in line and "`" not in line else line for line in reasons(case.get("message"), language)) or case["result"]]
    if doing:
        lines.append(f"**{say['step']}:** {cut(doing, 150)} ({say['after'].format(time=duration(case.get('seconds')))})"
                     + (f"\n**{say['before']}:** {' → '.join(cut(name, 60) for name in steps[-4:-1])}" if len(steps) > 1 else ""))
    errors = [f"• {cut((error['message'] or error['type']).splitlines()[0], 200)}" + (f" ×{error['count']}" if error["count"] > 1 else "") for error in (case.get("errors") or [])[:3]]
    if errors:
        lines.append(f"**{say['errors']}:**\n" + "\n".join(errors) + (f"\n`{source_of(case)}`" if source_of(case) else ""))
    raw = first_line(case.get("message"), 300).replace("`", "'")
    if raw and explain(case.get("message"), language) != raw:
        lines.append(f"{say['raw']}: `{raw}`")
    if link:
        lines.append(f"[📁 {say['steps']}]({link})")
    files = failed_picture(case, folder)
    embed = {"title": cut(f"{number}. {case['id']}", 200), "color": RED, "description": cut("\n\n".join(lines), 4000), "footer": {"text": cut(f"{case.get('title') or case['id']} · {plan['device']}", 300)}}
    if files:
        embed["image"] = {"url": f"attachment://{files[0][0]}"}
    if not link and case.get("log"):
        files = [*files, (f"{case['id']}-log.txt", log_of(case))]
    return {"embeds": [embed]}, files


def step_summary(message):
    """The same summary as Markdown, for the run's page on GitHub."""
    embed, lines = message["embeds"][0], []
    for line in re.sub(r" → <@.*", "", embed["description"]).splitlines():
        if lines and lines[-1].startswith(">") and not line.startswith(">"):
            lines.append("")   # or the line would go on with the quote
        lines.append(line if line.startswith((">", "•")) or not line else line + "  ")
    fields = [f"\n**{field['name']}:**\n\n{(chr(10) + '```' + chr(10) * 2).join(field['value'].rsplit(chr(10) + '```', 1))}\n" if field["value"].startswith("```") else f"**{field['name']}:** {' / '.join(field['value'].splitlines())}  " for field in embed["fields"]]
    return "\n".join([f"### {embed['title']}", "", *lines, "", *fields]) + "\n"


def problem_message(plan, folder, is_kept=False):
    """What went wrong around the game (crash, hang, no report), with the picture of a hang, and the logs unless Drive has them."""
    files = []
    for path in sorted([*folder.glob("hang-*.png"), *(() if is_kept else [*folder.glob("crash-*.txt"), *folder.glob("logcat.txt")])]):
        files.append((path.name, path.read_bytes()[-MAX_FILE:] if path.suffix == ".txt" else path.read_bytes()))
    text = "\n".join(f"• {cut(problem, 400)}" for problem in plan["problems"])
    return {"embeds": [{"title": f"⚠️ {plan['name']}", "color": RED, "description": cut(text, 4000), "footer": {"text": plan["device"] or "no device"}}]}, files[:FILES_PER_MESSAGE]


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--results", type=Path, required=True, help="folder with suite.json")
    parser.add_argument("--build", type=Path, help="build.json of fetch_firebase_build.py")
    parser.add_argument("--title", default="Build", help="which kind of build, e.g. Development")
    parser.add_argument("--commit", default="", help="text about the commit")
    parser.add_argument("--run-url", default="")
    parser.add_argument("--config", default="", help="the project's .github/discord.json")
    parser.add_argument("--login", action="append", default=[], help="GitHub login of who made the build; called when a test fails")
    parser.add_argument("--seed", default="0", help="picks the line, e.g. the run number")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    build = json.loads(args.build.read_text(encoding="utf-8")) if args.build and args.build.is_file() else {}
    path = args.results / "suite.json"
    suite = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"suite": "", "passed": False, "seconds": 0, "devices": [], "plans": [], "problems": ["The tests did not start, see the CI run"]}
    try:
        suite["suspects"] = json.loads((args.results / "suspects.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        suite["suspects"] = []
    voice = Voice.load(args.config)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as file:
            file.write(step_summary(summary_message(suite, args.run_url, voice, folder=args.results, build=build)))

    webhook = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    token, channel = os.environ.get("DISCORD_BOT_TOKEN", "").strip(), os.environ.get("DISCORD_QA_CHANNEL", "").strip()
    if not webhook and not (token and channel) and not args.dry_run:
        print("::notice::DISCORD_WEBHOOK_URL is not set: nothing posted")
        return 0

    thread = Thread(webhook, token, os.environ.get("DISCORD_THREAD_ID", "").strip(), args.dry_run, channel)
    report = brief_message(suite, args.run_url, voice, args.login, args.seed, args.results, build, args.title, args.commit)
    if suite["passed"] and not voice.reports_clean(suite["suite"]):
        thread.answer_build(report, args.run_url, build.get("build", ""))
        print("Nothing failed: the report is an answer to the build's message")
        return 0
    name = f"{'❌' if not suite['passed'] else '⚠️' if suite['suspects'] else '✅'} {args.title} {build.get('version', '')} ({build.get('build', '?')}) · QA {suite['suite']}"
    thread.open(name, build_message(build, args.title, args.commit, args.run_url), args.run_url, build.get("build", ""))
    thread.post(report)
    is_kept = bool(drive_link(args.results))
    for plan in suite["plans"]:
        for payload, files in table_messages(plan, args.results / plan["name"], is_kept):
            thread.post(payload, files)
    for plan in suite["plans"]:
        if plan["problems"]:
            thread.post(*problem_message(plan, args.results / plan["name"], is_kept))
    for number, (plan, case) in enumerate(failures_of(suite)[:MOST_FAILURES], 1):
        thread.post(*failure_message(number, plan, case, args.results / plan["name"], voice.language, drive_link(args.results, f"{plan['name']}/{case['id']}")))
    print("Posted to Discord")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DiscordError as error:
        print(f"::warning title=QA results not posted::{error}")
        sys.exit(1)
