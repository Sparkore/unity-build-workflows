"""The QA job: tone and mentions, the Discord messages, the set-up check and the wiring of the workflow."""
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts/common"), str(ROOT / "scripts/qa")]
import discord_voice  # noqa: E402
import fetch_firebase_build  # noqa: E402
import find_suspects  # noqa: E402
import post_results_discord as results  # noqa: E402
import setup_qa  # noqa: E402

DEV, ROLE = "100000000000000001", "100000000000000002"
CONFIG = {
    "voice": {"style": "fun", "language": "vi"},
    "people": {"Dev": DEV, "designers": f"role:{ROLE}", "broken": "not an id"},
    "owners": {"boss": ["designers"], "build": ["dev"], "*": ["dev", "broken", "nobody"]},
}


def suite(*cases, problems=(), devices=1):
    plan = {"name": "plan", "device": "Phone", "passed": not problems and all(case[1] == "Pass" for case in cases), "problems": list(problems), "cases": [dict({"id": name, "result": result, "log": ["step"]}, **more) for name, result, more in cases]}
    return {"suite": "smoke", "passed": not problems and all(case[1] == "Pass" for case in cases), "seconds": 61, "devices": [{"serial": "1", "name": "Phone"}] * devices, "problems": [], "plans": [plan]}


class TestVoice:
    def test_without_a_section_nothing_is_said_and_nobody_is_called(self, tmp_path):
        for voice in (discord_voice.Voice(), discord_voice.Voice.load(tmp_path / "missing.json"), discord_voice.Voice({"voice": "x", "people": [], "owners": 3})):
            assert voice.line("fail") == "" and voice.who(["boss"], ["dev"]) == []

    def test_broken_file_is_plain(self, tmp_path):
        (tmp_path / "discord.json").write_text("{", encoding="utf-8")
        assert discord_voice.Voice.load(tmp_path / "discord.json").line("fail") == ""

    @pytest.mark.parametrize("language", ["vi", "en"])
    def test_every_event_has_lines(self, language):
        assert set(discord_voice.LINES[language]) == {"pass", "suspect", "fail", "crash", "timeout", "no_device", "build_failed", "build_ok"}

    def test_own_lines_replace_the_built_in_ones(self):
        voice = discord_voice.Voice({"voice": {"style": "fun", "lines": {"pass": ["ours"]}}})
        assert voice.line("pass", 1) == "ours" and voice.line("fail", 7) == voice.line("fail", 7) != ""

    def test_owner_of_the_test_and_the_author_are_called_once(self):
        voice = discord_voice.Voice(CONFIG)
        assert voice.who(["boss"]) == [f"role:{ROLE}"]
        assert voice.who(["boss", "other"], ["DEV", "stranger", ""]) == [DEV, f"role:{ROLE}"]

    def test_command_calls_people_for_a_failed_build_only(self, tmp_path):
        (tmp_path / "d.json").write_text(json.dumps(CONFIG), encoding="utf-8")
        said = {event: json.loads(subprocess.run([sys.executable, str(ROOT / "scripts/common/discord_voice.py"), "--config", str(tmp_path / "d.json"), "--event", event],
                                                 capture_output=True, check=True).stdout) for event in ("build_failed", "build_ok")}
        assert f"<@{DEV}>" in said["build_failed"]["content"] and said["build_failed"]["allowed_mentions"]["users"] == [DEV]
        assert "<@" not in said["build_ok"]["content"]


    def test_error_text_picks_the_team_before_the_test_does(self):
        voice = discord_voice.Voice({**CONFIG, "rules": [{"match": "(", "who": ["dev"]}, {"who": 1}, {"match": "sprite", "who": ["designers"]}]})
        assert voice.who([("home", "Unable to load Sprite: key")]) == [f"role:{ROLE}"]
        assert voice.who([("home", "NullReferenceException")]) == [DEV] and voice.who([("boss", "")]) == [f"role:{ROLE}"]


class TestSuspects:
    RULES = find_suspects.rules_of({})

    def run(self, history, number, rules=None, **values):
        return [one["metric"] for one in find_suspects.compare({f"{name}|t|d": value for name, value in values.items()}, str(number), history, rules or self.RULES)]

    def usual(self, **values):
        history = {}
        for number in range(6):
            assert self.run(history, number, **values) == []
        return history

    def test_growth_is_reported_once(self):
        history = self.usual(size=150)
        assert self.run(history, 10, size=154) == [] and self.run(history, 11, size=170) == ["size"]
        assert self.run(history, 11, size=170) == ["size"], "the same build again"
        assert all(self.run(history, number, size=171) == [] for number in range(12, 40))
        assert self.run(history, 40, size=190) == ["size"]

    def test_growth_after_a_recovery_is_reported_again(self):
        history = self.usual(size=150)
        assert self.run(history, 10, size=170) == ["size"] and self.run(history, 11, size=150) == [] and self.run(history, 12, size=168) == ["size"]

    def test_noisy_metric_needs_two_builds(self):
        history = self.usual(fps=50)
        assert self.run(history, 10, fps=35) == [] and self.run(history, 11, fps=50) == []
        assert self.run(history, 12, fps=35) == [] and self.run(history, 12, fps=35) == [] and self.run(history, 13, fps=36) == ["fps"]
        assert self.run(history, 14, fps=70) == [], "better is fine"

    def test_limit_needs_no_history_and_is_said_once(self):
        history = {}
        assert self.run(history, 1, heat=44) == ["heat"] and self.run(history, 2, heat=44) == []

    def test_project_changes_the_limits(self):
        rules = find_suspects.rules_of({"suspects": {"size": {"percent": 1, "least": 1}, "memory": False}})
        history = self.usual(size=150, memory=400)
        assert self.run(history, 10, rules, size=153, memory=900) == ["size"]

    def test_only_tests_that_passed_are_measured(self, tmp_path):
        performance = {"frames": 900, "averageFps": 50, "memoryEndMb": 470, "hitches": 9}
        given = suite(("start", "Pass", {"seconds": 14}), ("a", "Pass", {"performance": performance}), ("b", "Error", {"performance": performance}), ("c", "Pass", {"performance": {**performance, "frames": 9}}))
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/device.json").write_text('[{"temperature": 30}, {"temperature": 36}]')
        assert find_suspects.measure(given, {"sizeMb": 149}, tmp_path) == {
            "size||": 149, "load|start|Phone": 14, "memory|a|Phone": 470, "fps|a|Phone": 50, "hitches|a|Phone": 9, "memory|c|Phone": 470, "heat||Phone": 36}


class TestReport:
    def run(self, monkeypatch, tmp_path, given, suspects=None, config=None):
        """Runs the script on made-up results; the requests that it sends."""
        sent = []

        def send(method, url, payload=None, files=(), token=None):
            sent.append((method, url, payload))
            return [{"id": "5", "embeds": [{"url": "https://run/1"}]}] if url.endswith("messages?limit=50") else {"channel_id": "9", "type": 0, "id": "77"}

        (tmp_path / "suite.json").write_text(json.dumps(given), encoding="utf-8")
        (tmp_path / "build.json").write_text('{"build": "7"}')
        (tmp_path / "discord.json").write_text(json.dumps(config or CONFIG), encoding="utf-8")
        if suspects:
            (tmp_path / "suspects.json").write_text(json.dumps(suspects), encoding="utf-8")
        monkeypatch.setattr(results, "send", send)
        monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord/webhook")
        monkeypatch.setenv("DISCORD_BOT_TOKEN", "token")
        for name in ("DISCORD_QA_CHANNEL", "DISCORD_THREAD_ID", "GITHUB_STEP_SUMMARY"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setattr(sys, "argv", ["x", "--results", str(tmp_path), "--build", str(tmp_path / "build.json"), "--config", str(tmp_path / "discord.json"), "--run-url", "https://run/1"])
        assert results.main() == 0
        return sent

    def test_clean_build_gets_a_tick_and_no_message(self, monkeypatch, tmp_path):
        sent = self.run(monkeypatch, tmp_path, suite(("a", "Pass", {})))
        assert [method for method, _, _ in sent if method != "GET"] == ["PUT"] and "/channels/9/messages/5/reactions/" in sent[-1][1]

    def test_project_can_ask_for_every_build(self, monkeypatch, tmp_path):
        assert any(url.endswith("/threads") for _, url, _ in self.run(monkeypatch, tmp_path, suite(("a", "Pass", {})), config={**CONFIG, "qa": {"report": "always"}}))

    def test_suspicious_build_calls_the_owner_of_the_metric(self, monkeypatch, tmp_path):
        config = {**CONFIG, "owners": {**CONFIG["owners"], "size": ["designers"]}}
        sent = self.run(monkeypatch, tmp_path, suite(("a", "Pass", {})), [{"metric": "size", "test": "", "text": "Build size: 150 → 170 MB (+13%)"}], config)
        summary = next(payload for _, _, payload in sent if payload and "150 → 170" in json.dumps(payload, ensure_ascii=False))
        assert summary["allowed_mentions"]["roles"] == [ROLE] and "SUSPICIOUS" in summary["embeds"][0]["title"]


class TestMessages:
    @pytest.mark.parametrize("given, event", [
        (suite(("a", "Pass", {})), "pass"),
        (suite(("a", "Fail", {})), "fail"),
        (suite(("a", "Died", {})), "crash"),
        (suite(("a", "Pass", {}), problems=["Launch 0: the game died"]), "crash"),
        (suite(("a", "Timeout", {})), "timeout"),
        (suite(problems=["Not run: no device was ready"], devices=0), "no_device"),
    ])
    def test_event(self, given, event):
        assert results.event_of(given) == event

    def test_summary_calls_the_owner_of_what_failed(self):
        message = results.summary_message(suite(("boss", "Fail", {"message": "no boss"}), ("home", "Pass", {})), "https://run", discord_voice.Voice(CONFIG))
        assert f"<@&{ROLE}>" in message["content"] and message["allowed_mentions"] == {"parse": [], "users": [], "roles": [ROLE]}
        assert "no boss" in message["embeds"][0]["description"] and "1/2" in message["embeds"][0]["title"]

    def test_summary_says_where_it_broke_and_what_is_odd(self):
        failed = {"title": "All lessons", "message": "Waited 30 s\nstack", "step": "Guide: b", "seconds": 75, "log": ["0.0 == Guide: a", "1.5 tap x", "9.0 == Guide: b"]}
        given = suite(("tutorial", "Fail", failed), ("home", "Pass", {"warnings": ["tap lost", "tap lost"]}), ("shop", "Pass", {"warnings": ["tap lost"]}))
        text = results.summary_message(given, "")["embeds"][0]["description"]
        assert "All lessons" in text and "> Waited 30 s\n" in text and "at step 2, *Guide: b*, after 1m 15s on Phone" in text
        assert "tap lost ×3 (`home`, `shop`)" in text and text.index("tutorial") < text.index("tap lost") < text.index("✅ Passed")

    def test_summary_names_the_line_that_threw(self):
        error = {"type": "Exception", "message": "x", "count": 1, "stack": "Lib.Get () (at ./Library/PackageCache/a/B.cs:240)\nGame.Open () (at Assets/Scripts/Shop.cs:152)"}
        message = results.summary_message(suite(("shop", "Error", {"message": "1 error", "errors": [error]})), "", discord_voice.Voice(CONFIG))
        assert "> `Assets/Scripts/Shop.cs:152`" in message["embeds"][0]["description"]
        assert "<@" in message["embeds"][0]["description"] and "<@" not in results.step_summary(message)

    def test_summary_says_which_device_played_what(self, tmp_path):
        given = suite(("a", "Pass", {"performance": {"frames": 600, "averageFps": 60}}), ("b", "Pass", {"performance": {"frames": 600, "averageFps": 30}}))
        given["plans"][0]["seconds"] = 90
        given["plans"].append({"name": "other", "device": "Tablet", "problems": [], "passed": False, "cases": []})
        given["plans"][0]["passed"] = True
        given["devices"].append({"serial": "2", "name": "Tablet"})
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/device.json").write_text('[{"pssMb": 700, "temperature": 30}, {"pssMb": 812, "temperature": 36.4}]')
        fields = {field["name"]: field["value"] for field in results.summary_message(given, "", folder=tmp_path)["embeds"][0]["fields"]}
        assert fields["📱 Phone"] == "✅ plan 1m 30s\nbusy 1m 30s · 40 FPS · up to 812 MB · 36 °C" and fields["📱 Tablet"].startswith("❌ other")

    def test_long_summary_fits_in_one_message(self):
        many = [(f"test-{i}", "Fail", {"title": "t" * 200, "message": "m" * 900, "step": "s" * 200, "warnings": [f"w{i}" * 200]}) for i in range(40)] + [(f"ok-{i}", "Pass", {}) for i in range(200)]
        given = suite(*many)
        given["devices"] = [{"serial": str(i), "name": f"Phone {i}" + "x" * 300} for i in range(9)]
        given["plans"] = [dict(given["plans"][0], device=device["name"], name="n" * 90, passed=False) for device in given["devices"] for _ in range(9)]
        embed = results.summary_message(given, "https://run")["embeds"][0]
        assert len(embed["description"]) <= 4096 and all(len(field["value"]) <= 1024 and len(field["name"]) <= 256 for field in embed["fields"])
        assert len(embed["title"]) + len(embed["description"]) + sum(len(field["name"]) + len(field["value"]) for field in embed["fields"]) <= 6000

    def test_picture_of_the_failure_is_shown_first(self, tmp_path):
        (tmp_path / "plan").mkdir()
        for name in ("1.jpg", "2-failed.jpg"):
            (tmp_path / "plan" / name).write_bytes(b"x")
        given = suite(("ok", "Pass", {"screenshots": ["1.jpg"]}), ("bad", "Fail", {"screenshots": ["1.jpg", "2-failed.jpg"]}))
        assert [name for name, _ in results.failed_picture(given, tmp_path)] == ["2-failed.jpg"]
        assert [name for name, _ in next(results.case_messages(given["plans"][0], given["plans"][0]["cases"][1], tmp_path / "plan"))[1]] == ["bad-log.txt", "2-failed.jpg", "1.jpg"]

    def test_a_pass_calls_nobody(self):
        message = results.summary_message(suite(("home", "Pass", {})), "", discord_voice.Voice(CONFIG), ["dev"])
        assert "<@" not in message["content"] and message["allowed_mentions"]["users"] == []

    def test_pictures_go_on_in_further_messages(self, tmp_path):
        names = [f"{i:02}.jpg" for i in range(14)]
        for name in names:
            (tmp_path / name).write_bytes(b"x")
        given = suite(("home", "Pass", {"screenshots": [*names, names[0], "gone.jpg"]}))["plans"][0]
        messages = list(results.case_messages(given, given["cases"][0], tmp_path))
        assert [len(files) for _, files in messages] == [10, 5]

    def test_text_channel_falls_back_to_the_known_thread(self, monkeypatch):
        sent = []

        def send(method, url, payload=None, files=(), token=None):
            sent.append((url, payload))
            if "thread_name" in payload:
                raise results.DiscordError(400, "Webhooks can only create threads in forum channels")
            return {}

        monkeypatch.setattr(results, "send", send)
        thread = results.Thread("https://discord/webhook?x=1", "", "123", False)
        thread.open("Build 7", {"embeds": []}, "")
        assert "thread_id=123" in sent[-1][0] and sent[-1][1]["content"] == "## Build 7"
        assert all(payload["allowed_mentions"] == {"parse": []} for _, payload in sent)

    def test_bot_makes_the_thread_and_forwards_the_build(self, monkeypatch):
        sent = []

        def send(method, url, payload=None, files=(), token=None):
            sent.append((method, url, payload))
            if url.endswith("messages?limit=50"):
                return [{"id": "5", "embeds": [{"url": "https://run/1"}]}] if "/channels/123/" in url else []
            return {"channel_id": "9", "type": 0, "id": "77"}

        monkeypatch.setattr(results, "send", send)
        thread = results.Thread("https://discord/webhook", "token", "123", False)
        thread.open("Build 7", {"embeds": []}, "https://run/1")
        assert thread.id == "77" and sent[-1][2]["message_reference"] == {"type": 1, "message_id": "5", "channel_id": "123", "fail_if_not_exists": False}

    def test_build_played_again_is_found_by_its_number(self, monkeypatch):
        messages = [{"id": "3", "embeds": [{"value": "[#18](https://run/3)"}]}, {"id": "2", "embeds": [{"value": "[#7](https://run/2)"}]}, {"id": "1", "embeds": [{"value": "[#7](https://run/1)"}]}]
        monkeypatch.setattr(results, "send", lambda *_, **__: messages)
        thread = results.Thread("https://discord/webhook", "token", "123", False)
        assert thread.find_build_message("9", "https://run/99", "7") == ("123", "2")
        assert thread.find_build_message("9", "https://run/1", "7") == ("123", "1")
        assert thread.find_build_message("9", "https://run/99", "8") == (None, None)

    @pytest.mark.parametrize("existing", [True, False])
    def test_qa_channel_gets_a_webhook_of_the_bot_once(self, monkeypatch, existing):
        sent, own = [], {"id": "40", "token": "own", "user": {"id": "1"}}

        def send(method, url, payload=None, files=(), token=None):
            sent.append((method, url, payload))
            if url.endswith("/users/@me"):
                return {"id": "1", "username": "Bot"}
            if url.endswith("/channels/500/webhooks") and method == "GET":
                return [{"id": "39", "token": "other", "user": {"id": "2"}}, *([own] if existing else [])]
            if url.endswith("/channels/500/webhooks"):
                return own
            if url.endswith("messages?limit=50"):
                return [{"id": "5", "embeds": [{"url": "https://run/1"}]}] if "/channels/9/" in url else []
            return {"channel_id": "500" if "/webhooks/40/own" in url else "9", "type": 0, "id": "77"}

        monkeypatch.setattr(results, "send", send)
        thread = results.Thread("https://discord/webhook", "token", "123", False, "500")
        thread.open("Build 7", {"embeds": []}, "https://run/1")
        thread.post({"content": "x"})
        assert sum(method == "POST" and url.endswith("/channels/500/webhooks") for method, url, _ in sent) == (0 if existing else 1)
        assert any(method == "POST" and url.endswith("/channels/500/threads") for method, url, _ in sent)
        assert any((payload or {}).get("message_reference", {}).get("channel_id") == "9" for _, _, payload in sent)
        assert "/webhooks/40/own?" in sent[-1][1] and "thread_id=77" in sent[-1][1]

    def test_closed_qa_channel_leaves_the_build_channel(self, monkeypatch):
        sent = []

        def send(method, url, payload=None, files=(), token=None):
            sent.append((method, url))
            if "/channels/500/" in url:
                raise results.DiscordError(403, "Missing Access")
            return [] if url.endswith("messages?limit=50") else {"channel_id": "9", "type": 0, "id": "77"}

        monkeypatch.setattr(results, "send", send)
        thread = results.Thread("https://discord/webhook", "token", "123", False, "500")
        thread.open("Build 7", {"embeds": []}, "")
        assert ("POST", f"{results.API}/channels/9/threads") in sent and thread.webhook == "https://discord/webhook"


def test_firebase_release_is_found_by_build_number(monkeypatch):
    class Answer:
        def __init__(self, data): self.data = data
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self, *_): return json.dumps(self.data).encode()

    pages = {"": {"releases": [{"buildVersion": "9"}], "nextPageToken": "n"}, "n": {"releases": [{"buildVersion": "7"}]}}
    monkeypatch.setattr(fetch_firebase_build.urllib.request, "urlopen", lambda request, timeout: Answer(pages["n" if "pageToken=n" in request.full_url else ""]))
    assert fetch_firebase_build.find_release("t", "1:2:android:3", "7")["buildVersion"] == "7"
    assert fetch_firebase_build.find_release("t", "1:2:android:3", "")["buildVersion"] == "9"
    with pytest.raises(SystemExit):
        fetch_firebase_build.find_release("t", "1:2:android:3", "8")


class TestSetup:
    def project(self, root):
        (root / "Game/ProjectSettings").mkdir(parents=True)
        (root / "Game/ProjectSettings/ProjectVersion.txt").write_text("m_EditorVersion: 6000.0.26f1")
        (root / ".gitmodules").write_text('[submodule "x"]\n\tpath = Game/Packages/com.gdk.core\n\turl = git@github.com:o/r.git\n')
        (root / "Game/Packages/com.gdk.core/DebugModule/QA/Tools~").mkdir(parents=True)
        (root / "Game/Packages/com.gdk.core/DebugModule/QA/Tools~/qa.py").write_text("")
        (root / "Game/qa.json").write_text('{"package": "com.a.b", "suites": {"smoke": [{}], "full": [{}]}}')

    def test_apply_writes_the_workflow_for_the_project_folder(self, tmp_path, capsys):
        self.project(tmp_path)
        report = setup_qa.Report()
        setup_qa.check_files(tmp_path, report, apply=True)
        written = yaml.safe_load((tmp_path / ".github/workflows/13-qa.yml").read_text(encoding="utf-8"))
        assert written["jobs"]["qa"]["with"]["project-path"] == "Game"
        assert report.missing == 1 and "the job `qa` in the build workflow" in capsys.readouterr().out

    def test_an_existing_file_is_never_replaced(self, tmp_path):
        self.project(tmp_path)
        (tmp_path / ".github/workflows").mkdir(parents=True)
        (tmp_path / ".github/workflows/13-qa.yml").write_text("name: mine\n")
        setup_qa.check_files(tmp_path, setup_qa.Report(), apply=True)
        assert (tmp_path / ".github/workflows/13-qa.yml").read_text() == "name: mine\n"


class TestWiring:
    def load(self, path):
        return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))

    def test_template_gives_every_secret_and_known_inputs(self):
        called = self.load(".github/workflows/qa-android.yml")[True]["workflow_call"]
        job = self.load("templates/consumer-13-qa.yml")["jobs"]["qa"]
        assert set(job["secrets"]) == set(called["secrets"]) and set(job["with"]) <= set(called["inputs"])
        assert job["uses"].endswith("@" + job["with"]["toolkit-ref"])

    def test_git_bash_comes_before_every_bash_step(self):
        steps = self.load(".github/workflows/qa-android.yml")["jobs"]["qa"]["steps"]
        assert "GITHUB_PATH" in steps[0]["run"] and steps[0]["shell"] == "powershell"

    def test_no_artifact_and_no_cache(self):
        text = (ROOT / ".github/workflows/qa-android.yml").read_text(encoding="utf-8")
        assert "upload-artifact" not in text and "download-artifact" not in text and "actions/cache" not in text

    def test_build_template_passes_what_the_qa_template_takes(self):
        job = self.load("templates/consumer-10-build-development.yml")["jobs"]["qa"]
        assert set(job["with"]) <= set(self.load("templates/consumer-13-qa.yml")[True]["workflow_call"]["inputs"])

    def test_example_config_is_valid(self):
        voice = discord_voice.Voice.load(ROOT / "templates/discord.example.json")
        assert voice.is_fun and voice.who(["test-id", "build"])

    def test_emulator_script_is_ascii(self):
        assert (ROOT / "scripts/qa/setup_emulators.ps1").read_text(encoding="utf-8").isascii()
