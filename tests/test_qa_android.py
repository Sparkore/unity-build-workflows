"""The QA job: tone and mentions, the Discord messages, the set-up check and the wiring of the workflow."""
import json
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts/common"), str(ROOT / "scripts/qa")]
import discord_voice  # noqa: E402
import fetch_firebase_build  # noqa: E402
import find_suspects  # noqa: E402
import post_results_discord as results  # noqa: E402
import report_stats  # noqa: E402
import report_words  # noqa: E402
import setup_qa  # noqa: E402
import upload_results_drive as drive  # noqa: E402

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

    def test_size_is_compared_with_the_smallest_build(self):
        history = {}
        assert all(self.run(history, number, size=235) == [] for number in range(10)) and self.run(history, 10, size=185) == []
        assert self.run(history, 11, size=197) == ["size"], "the median is still 235"
        assert self.run(history, 12, size=198) == []
        history = {}
        grown = [185 + 2 * number for number in range(20) if self.run(history, number, size=185 + 2 * number)]
        assert grown == [195, 205, 217], "a little every build is said too"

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

    def test_report_without_failures_answers_the_build(self, monkeypatch, tmp_path):
        sent = self.run(monkeypatch, tmp_path, suite(("a", "Pass", {})))
        (method, url, payload), = [one for one in sent if one[0] != "GET"]
        assert method == "POST" and url.endswith("/channels/9/messages") and payload["message_reference"]["message_id"] == "5"
        assert "1/1" in payload["embeds"][0]["title"] and payload["allowed_mentions"]["users"] == [] and "Độ ổn định" in json.dumps(payload, ensure_ascii=False)

    @pytest.mark.parametrize("closed", ["messages?limit=50", "/messages"])
    def test_without_the_message_the_report_goes_to_the_thread_of_the_builds(self, monkeypatch, closed):
        sent = []

        def send(method, url, payload=None, files=(), token=None):
            if url.endswith(closed) and token:
                raise results.DiscordError(403, "Missing Access")
            sent.append((method, url))
            return [{"id": "5", "embeds": [{"url": "https://run/1"}]}] if url.endswith("messages?limit=50") else {"channel_id": "9"}

        monkeypatch.setattr(results, "send", send)
        results.Thread("https://discord/webhook", "token", "123", False).answer_build({"embeds": []}, "https://run/1", "7")
        assert sent[-1] == ("POST", "https://discord/webhook?wait=true&thread_id=123")

    def test_project_can_ask_for_every_build(self, monkeypatch, tmp_path):
        assert any(url.endswith("/threads") for _, url, _ in self.run(monkeypatch, tmp_path, suite(("a", "Pass", {})), config={**CONFIG, "qa": {"report": "always"}}))

    def test_suite_can_be_reported_every_time_to_its_readers(self, monkeypatch, tmp_path):
        config = {**CONFIG, "qa": {"report": "issues", "suites": {"balance": {"report": "always", "who": ["designers"]}, "broken": 3}}}
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/campaign-play.csv").write_text("a,b")
        (tmp_path / "plan/campaign-play-summary.txt").write_text("27 of 30 chapters", encoding="utf-8")
        (tmp_path / "drive.json").write_text('{"url": "https://drive/1"}')
        clean = suite(("a", "Pass", {}))
        posts = [payload for _, _, payload in self.run(monkeypatch, tmp_path, {**clean, "suite": "balance"}, config=config) if payload and "embeds" in payload]
        assert posts[0]["allowed_mentions"]["roles"] == [ROLE] and f"<@&{ROLE}>" in posts[0]["content"] and "https://drive/1" in json.dumps(posts[0])
        assert "27 of 30 chapters" in posts[1]["embeds"][0]["description"]
        assert not any(url.endswith("/threads") for _, url, _ in self.run(monkeypatch, tmp_path, clean, config=config)), "the other suites make no thread"

    def test_suspicious_build_calls_the_owner_of_the_metric(self, monkeypatch, tmp_path):
        config = {**CONFIG, "owners": {**CONFIG["owners"], "size": ["designers"]}}
        sent = self.run(monkeypatch, tmp_path, suite(("a", "Pass", {})), [{"metric": "size", "test": "", "text": "Build size: 150 → 170 MB (+13%)"}], config)
        summary = next(payload for _, _, payload in sent if payload and "150 → 170" in json.dumps(payload, ensure_ascii=False))
        assert summary["allowed_mentions"]["roles"] == [ROLE] and "có số liệu lạ" in summary["embeds"][0]["title"]


class TestTables:
    def test_only_what_is_for_people_is_posted(self, tmp_path):
        for name in ("a.csv", "perk-findings.txt", "logcat.txt", "crash-0.txt", "result.json", "empty.csv"):
            (tmp_path / name).write_text("" if name == "empty.csv" else "x")
        (_, files), = results.table_messages({"name": "perks"}, tmp_path)
        assert [name for name, _ in files] == ["a.csv", "perk-findings.txt"]

    def test_a_plan_without_tables_says_nothing(self, tmp_path):
        assert list(results.table_messages({"name": "home"}, tmp_path)) == [] and list(results.table_messages({"name": "home"}, tmp_path / "gone")) == []

    def test_with_drive_only_pictures_are_attached(self, tmp_path):
        for name in ("a.csv", "a-summary.txt", "crash-0.txt", "hang-0.png", "logcat.txt"):
            (tmp_path / name).write_text("x")
        assert [files for _, files in results.table_messages({"name": "perks"}, tmp_path, True)] == [[]]
        plan = {"name": "perks", "device": "Phone", "problems": ["Launch 0: the game died"]}
        assert [name for name, _ in results.problem_message(plan, tmp_path, True)[1]] == ["hang-0.png"]
        assert len(results.problem_message(plan, tmp_path)[1]) == 3

    def test_many_tables_go_on_in_further_messages(self, tmp_path):
        for number in range(12):
            (tmp_path / f"{number:02}.csv").write_text("x")
        assert [len(files) for _, files in results.table_messages({"name": "p"}, tmp_path)] == [10, 2]


class TestDrive:
    """A made-up Google Drive: folders and files in memory."""

    binned = []

    def upload(self, monkeypatch, tmp_path, fail=None, runs=("1-1",), given=None, more=(), builds=()):
        files, uploads = {}, {}

        class Answer(io.BytesIO):
            headers = {}

        def urlopen(request, timeout):
            assert request.headers["Authorization"] == "Bearer token" and ("supportsAllDrives=true" in request.full_url or request.method == "PUT")
            if fail:
                raise drive.urllib.error.HTTPError(request.full_url, fail, "", {}, io.BytesIO(b"File not found"))
            if request.method == "GET":
                query = drive.urllib.parse.parse_qs(drive.urllib.parse.urlparse(request.full_url).query)["q"][0]
                if "appProperties has" in query:
                    return Answer(json.dumps({"files": list(builds)}).encode())
                return Answer(json.dumps({"files": [{"id": key, "webViewLink": f"https://drive/{key}"} for key, one in files.items() if f"name = '{one['name']}' and '{one['parents'][0]}' in" in query]}).encode())
            if request.method == "PATCH":
                self.binned.append((request.full_url.split("?")[0].split("/")[-1], json.loads(request.data)))
                return Answer(b"{}")
            if request.method == "PUT":
                uploads[request.full_url]["data"] = request.data
                return Answer(json.dumps({"id": "s", "webViewLink": request.full_url.replace("up", "sheet")}).encode())
            about, key = json.loads(request.data), f"f{len(files) + len(uploads)}"
            if "uploadType" in request.full_url:
                uploads[f"https://up/{key}"] = {**about, "kind": request.headers["X-upload-content-type"]}
                answer = Answer(b"")
                answer.headers = {"Location": f"https://up/{key}"}
                return answer
            files[key] = about
            return Answer(json.dumps({"id": key, "webViewLink": f"https://drive/{key}"}).encode())

        (tmp_path / "plan").mkdir(exist_ok=True)
        for name in ("0.jpg", "1.jpg", "2.jpg"):
            (tmp_path / "plan" / name).write_bytes(b"x")
        (tmp_path / "plan/campaign-play.csv").write_text("a,b")
        (tmp_path / "plan/campaign-play-summary.txt").write_text("27 of 30", encoding="utf-8")
        (tmp_path / "suite.json").write_text(json.dumps(given or suite(("a", "Pass", {}))), encoding="utf-8")
        build = tmp_path.parent / f"{tmp_path.name}-build.json"
        build.write_text('{"version": "1.0", "build": "7"}')
        monkeypatch.setenv("FIREBASE_SERVICE_ACCOUNT_JSON", '{"client_email": "ci@project", "project_id": "project"}')
        monkeypatch.setattr(drive, "access_token", lambda account, scope: "token")
        monkeypatch.setattr(drive.urllib.request, "urlopen", urlopen)
        monkeypatch.setattr(drive.time, "sleep", lambda seconds: None)
        for run in runs:
            monkeypatch.setattr(sys, "argv", ["x", "--results", str(tmp_path), "--build", str(build), "--folder", "https://drive.google.com/drive/folders/ROOT?usp=sharing", "--title", "Development", "--run", run, *more])
            assert drive.main() == 0
        return files, list(uploads.values())

    def test_one_folder_for_a_build_and_one_in_it_for_each_run(self, monkeypatch, tmp_path):
        files, uploads = self.upload(monkeypatch, tmp_path, runs=("1-1", "2-1"))
        assert [(one["name"], one["parents"]) for one in files.values()] == [("Development 1.0 (7)", ["ROOT"]), ("PASS smoke #1-1", ["f0"]), ("PASS smoke #2-1", ["f0"])]
        assert [one["name"] for one in uploads] == ["Report", "campaign-play", "results.zip"] * 2

    def test_report_and_tables_open_in_google(self, monkeypatch, tmp_path):
        _, (report, table, archive) = self.upload(monkeypatch, tmp_path)
        assert report["mimeType"] == drive.DOC and "27 of 30" in report["data"].decode() and table["mimeType"] == drive.SHEET and table["kind"] == "text/csv"
        assert "mimeType" not in archive and "plan/campaign-play.csv" in zipfile.ZipFile(io.BytesIO(archive["data"])).namelist()
        assert "https://drive/" in results.drive_link(tmp_path)

    def test_a_workbook_takes_the_place_of_the_tables(self, monkeypatch, tmp_path):
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/Balance.xlsx").write_bytes(b"PK")
        _, uploads = self.upload(monkeypatch, tmp_path)
        assert [(one["name"], one.get("mimeType")) for one in uploads] == [("Report", drive.DOC), ("Balance", drive.SHEET), ("results.zip", None)]
        assert uploads[1]["kind"].endswith("spreadsheetml.sheet") and "plan/campaign-play.csv" in zipfile.ZipFile(io.BytesIO(uploads[2]["data"])).namelist()
        (message, files), = results.table_messages({"name": "plan"}, tmp_path / "plan", is_kept=True)
        assert "[Balance](https://sheet/" in message["embeds"][0]["description"] and files == []

    def test_each_environment_has_its_folder(self, monkeypatch, tmp_path):
        files, _ = self.upload(monkeypatch, tmp_path, more=("--environment", "staging"))
        assert [(one["name"], one["parents"], one.get("appProperties")) for one in files.values()] == [
            ("Staging", ["ROOT"], None), ("Development 1.0 (7)", ["f0"], drive.OURS), ("PASS smoke #1-1", ["f1"], None)]

    @pytest.mark.parametrize("environment, binned", [("staging", ["b7", "b9"]), ("production", []), ("development", [])])
    def test_old_builds_go_to_the_bin(self, monkeypatch, tmp_path, environment, binned):
        now = drive.datetime.datetime.now(drive.datetime.timezone.utc)
        builds = [{"id": f"b{i}", "name": f"Staging ({i})" + (" KEEP" if i == 8 else ""), "createdTime": (now - drive.datetime.timedelta(days=10 * i)).strftime("%Y-%m-%dT%H:%M:%S.000Z")} for i in (3, 9, 1, 2, 7, 8, 5, 6)]
        config = tmp_path.parent / f"{tmp_path.name}-discord.json"
        config.write_text('{"qa": {"keepDays": {"staging": 60, "development": "soon"}}}')
        self.binned.clear()
        self.upload(monkeypatch, tmp_path, more=("--environment", environment, "--config", str(config)), builds=builds)
        assert sorted(key for key, _ in self.binned) == binned and all(about == {"trashed": True} for _, about in self.binned)

    def test_a_failed_test_gets_a_folder_with_its_pictures(self, monkeypatch, tmp_path):
        given = suite(("ok", "Pass", {"screenshots": ["0.jpg"]}), ("bad", "Fail", {"screenshots": ["1.jpg", "gone.jpg", "2.jpg"]}))
        files, uploads = self.upload(monkeypatch, tmp_path, given=given)
        place = next(key for key, one in files.items() if one["name"] == "plan - bad")
        assert [one["name"] for one in uploads if one["parents"] == [place]] == ["log.txt", "1.jpg", "2.jpg"]
        assert results.drive_link(tmp_path, "plan/bad") == f"https://drive/{place}" and results.drive_link(tmp_path, "plan/ok") == ""

    @pytest.mark.parametrize("status", [404, 503])
    def test_closed_folder_is_a_warning_that_says_who_needs_access(self, monkeypatch, tmp_path, capsys, status):
        self.upload(monkeypatch, tmp_path, fail=status)
        assert "::warning" in (text := capsys.readouterr().out) and "ci@project" in text and results.drive_link(tmp_path) == ""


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
        embed = results.brief_message(given, "https://run", build={"version": "1", "build": "7", "sizeMb": 9}, commit="c" * 900)["embeds"][0]
        assert len(embed["description"]) <= 4096 and all(len(field["value"]) <= 1024 and len(field["name"]) <= 256 for field in embed["fields"])
        assert len(embed["title"]) + len(embed["description"]) + sum(len(field["name"]) + len(field["value"]) for field in embed["fields"]) <= 6000

    def test_only_the_picture_of_the_failure_is_shown(self, tmp_path):
        (tmp_path / "plan").mkdir()
        for name in ("1.jpg", "2-failed.jpg"):
            (tmp_path / "plan" / name).write_bytes(b"x")
        given = suite(("ok", "Pass", {"screenshots": ["1.jpg"]}), ("bad", "Fail", {"screenshots": ["1.jpg", "2-failed.jpg"]}))
        plan = given["plans"][0]
        message, files = results.failure_message(1, plan, plan["cases"][1], tmp_path / "plan")
        assert [name for name, _ in files] == ["2-failed.jpg", "bad-log.txt"] and message["embeds"][0]["image"] == {"url": "attachment://2-failed.jpg"}
        message, files = results.failure_message(1, plan, plan["cases"][1], tmp_path / "plan", link="https://drive/bad")
        assert [name for name, _ in files] == ["2-failed.jpg"] and "https://drive/bad" in message["embeds"][0]["description"], "Drive has the log and the other pictures"

    def test_a_pass_calls_nobody(self):
        message = results.summary_message(suite(("home", "Pass", {})), "", discord_voice.Voice(CONFIG), ["dev"])
        assert "<@" not in message["content"] and message["allowed_mentions"]["users"] == []

    def test_only_failures_get_a_message(self, monkeypatch, tmp_path):
        given = suite(("ok", "Pass", {"warnings": ["tap lost"]}), ("bad", "Fail", {"message": "Waited 30 s for the shop."}), ("later", "NotRun", {"message": "The game did not get back to its Home."}))
        embeds = [payload["embeds"][0] for _, _, payload in TestReport().run(monkeypatch, tmp_path, given) if payload and "embeds" in payload]
        assert [embed["title"] for embed in embeds] == ["❌ QA smoke · 1/3 bài đạt · 1 lỗi cần xem", "1. bad"]
        text = embeds[0]["description"]
        assert "Chờ 30 giây vẫn không thấy: the shop." in text and "**Chưa chạy được:** `later`" in text and "cần để ý**\n• tap lost (`ok`)" in text

    def test_many_failures_fit_and_are_counted(self, monkeypatch, tmp_path):
        many = [(f"test-{i}", "Fail", {"title": "t" * 400, "message": "m" * 5000, "step": "s" * 400, "errors": [{"type": "E", "message": "e" * 900, "count": 2, "stack": ""}] * 5}) for i in range(40)]
        embeds = [payload["embeds"][0] for _, _, payload in TestReport().run(monkeypatch, tmp_path, suite(*many)) if payload and "embeds" in payload]
        assert len(embeds) == 1 + results.MOST_FAILURES and f"và {40 - results.MOST_FAILURES} lỗi nữa" in embeds[0]["description"]
        for embed in embeds:
            assert len(embed["title"]) <= 256 and len(embed["description"]) <= 4096 and len(json.dumps(embed, ensure_ascii=False)) <= 6000

    def test_warnings_say_what_was_seen_and_on_which_tier(self):
        def plan(tier, fps):
            return {"name": f"perf-{tier}", "device": tier, "tier": tier, "each": True, "passed": True, "problems": [], "cases": [{"id": "crowd", "result": "Pass", "warnings": [f"FPS under the 60 wanted with 40/80 enemies: {fps}"]}]}
        given = suite(("many", "Pass", {"warnings": ["a", "b", "c", "d", "d"]}))
        given["plans"] = [plan("low", "20/9"), plan("high", "56/41"), *given["plans"]]
        assert results.odd_lines(given, "vi") == ["• **HIGH**: 56/41 FPS khi có 40/80 quái, mục tiêu 60 (`crowd`)", "• **LOW**: 20/9 FPS khi có 40/80 quái, mục tiêu 60 (`crowd`)", "• a · b · c (+1) (`many`)"]

    def test_data_of_the_live_sheet_are_named(self, tmp_path):
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/logcat.txt").write_text("I Unity: [RemoteContent] Online: env 'dev', app 1, asset schema 0, assets embedded (embedded, loaded True), data embedded (blueprints 0.0.2, embedded, loaded True), plan [x]\n"
                                                  "I Unity: [BlueprintReader] Loading all blueprints from GoogleDrive source\n")
        assert results.content_of(suite(("a", "Pass", {})), tmp_path, report_words.words("en")) == "assets the copy in the app, data Google Sheet"

    def test_summary_says_what_content_was_played(self, tmp_path):
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/logcat.txt").write_text("I Unity: [RemoteContent] Ready: env 'staging', app 1, asset schema 0, assets 0.10 (RemoteConfig, loaded True), data  (blueprints 0.0.2, Embedded, loaded True), plan [x]\n" * 2)
        assert results.content_of(suite(("a", "Pass", {})), tmp_path, report_words.words("en")) == "assets 0.10, data the copy in the app"
        assert "Played with" in json.dumps(results.brief_message(suite(("a", "Pass", {})), "", folder=tmp_path))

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



class TestStats:
    """The figures of the report."""
    FAST = {"frames": 900, "averageFps": 60, "p95FrameMs": 17, "worstFrameMs": 200, "hitches": 1, "memoryEndMb": 600}
    SLOW = {"frames": 900, "averageFps": 30, "p95FrameMs": 50, "worstFrameMs": 1900, "hitches": 9, "memoryEndMb": 700}

    def fields(self, given, folder=None, build=None):
        return {field["name"].split(" ", 1)[1]: field["value"] for field in report_stats.fields(given, build or {}, folder, report_words.words("en"))}

    def test_a_good_run(self, tmp_path):
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/device.json").write_text('[{"pssMb": 900, "temperature": 36}, {"pssMb": 1100, "temperature": 36}]')
        (tmp_path / "usual.json").write_text('{"fps": 47, "size": 150}')
        given = suite(("start", "Pass", {"seconds": 15, "performance": {**self.SLOW, "averageFps": 5}}), ("a", "Pass", {"seconds": 40, "performance": self.FAST}), ("b", "Pass", {"seconds": 35, "performance": self.SLOW}),
                      ("start", "Pass", {"seconds": 12, "launch": 1}), ("c", "Pass", {"seconds": 1, "launch": 1, "performance": {**self.SLOW, "frames": 9, "averageFps": 1}}))
        given["devices"] = [{"serial": "127.0.0.1:16448", "name": "Phone"}]
        found = self.fields(given, tmp_path, {"sizeMb": 154})
        assert "Crash: **0**" in found["Stability"] and "ANR: **0**" in found["Stability"] and "2 launches, 1m 43s" in found["Stability"]
        assert "**45 FPS** on average (usually 47)" in found["Performance"] and "**30 FPS** `b`" in found["Performance"] and "**1.9 s**" in found["Performance"] and "0.1 s: **10**" in found["Performance"]
        assert "highest: **1100 MB**" in found["Resources"] and "Home: **15 s**" in found["Resources"] and "Home: **12 s**" in found["Resources"] and "**154 MB** (build before 150)" in found["Resources"]
        assert "Emulator Phone" in found["Devices"] and "not what a phone reaches" in found["Devices"] and "°C" not in found["Devices"]

    def tiers(self, tmp_path):
        """A plan played by a phone and an emulator, and a normal one."""
        def plan(name, device, tier, most, pss, heat):
            (tmp_path / name).mkdir()
            (tmp_path / name / "device.json").write_text(json.dumps([{"pssMb": pss, "temperature": heat}]))
            cases = [{"id": "start", "result": "Pass", "seconds": 9}, {"id": "play", "result": "Pass", "seconds": 60, "performance": {**self.FAST, "averageFps": 58}}, {"id": "limit", "result": "Pass", "seconds": 60, "metrics": {"max60": most, "other": 5}, "performance": {**self.SLOW, "averageFps": 12}}]
            return {"name": name, "device": device, "tier": tier, "each": True, "passed": True, "problems": [], "cases": cases}
        given = suite(("a", "Pass", {"seconds": 40, "performance": self.FAST}))
        given["plans"] += [plan("perf-low", "LOW · Emu", "low", 40, 900, 36), plan("perf-high", "HIGH · Phone", "high", 200, 1300, 31)]
        given["devices"] = [{"serial": "127.0.0.1:1", "name": "LOW · Emu", "tier": "low"}, {"serial": "R5", "name": "HIGH · Phone", "tier": "high"}]
        return {**given, "metrics": {"max60": "Most enemies: 60 FPS", "never": "Not measured"}}

    def test_tiers_are_side_by_side(self, tmp_path):
        found = self.fields(self.tiers(tmp_path), tmp_path)
        rows = [line.split() for line in found["Device tiers"].splitlines()]
        assert rows[1:4] == [["HIGH", "LOW"], ["Normal", "play"], ["FPS", "58", "58"]] and rows[4][-2:] == ["1", "1"]
        assert rows[5:8] == [["Most", "enemies"], ["60", "FPS", "200", "40"], ["other", "5", "5"]]
        assert found["Device tiers"].endswith("```LOW: emulator, to compare builds and not phones.")
        assert ["Battery,", "°C", "31", "-"] in rows and ["Memory,", "MB", "1300", "900"] in rows and "Not measured" not in found["Device tiers"]
        assert "**59 FPS** on average" in found["Performance"]   # a test that overloads the device does not count
        assert "Device tiers" not in self.fields(suite(("a", "Pass", {"performance": self.FAST})))

    def test_the_table_fits_on_a_phone(self, tmp_path):
        given = self.tiers(tmp_path)
        given["plans"].append({**given["plans"][-1], "name": "perf-mid", "device": "MID", "tier": "mid"})
        given["metrics"]["other"] = "Group: a name that is much too long for its column"
        lines = report_stats.tier_table(given, tmp_path, report_words.words("vi")).split("```")[1].strip("\n").splitlines()
        assert max(len(line) for line in lines if "much too long" not in line) <= 34
        assert lines[lines.index(" a name that is much too long for its column") + 1].split() == ["5", "5", "5"]

    def test_discord_says_what_is_fine_in_few_words(self, tmp_path):
        given = self.tiers(tmp_path)
        fields = {field["name"].split(" ", 1)[1]: field["value"] for field in results.brief_message(given, "", folder=tmp_path)["embeds"][0]["fields"]}
        assert "Performance" not in fields and "900 MB" not in fields.get("Resources", "") and "58" in fields["Device tiers"]
        assert fields["Stability"].startswith("🟢 No crash, ANR, hang or error\n") and fields["Tests"].count("\n") == 0 and "perf-high 3/3" in fields["Tests"]
        given["plans"][0]["passed"] = False
        assert results.brief_message(given, "", folder=tmp_path)["embeds"][0]["fields"][-2]["value"].startswith("❌ plan 1/1")

    def test_the_table_stays_a_table_on_the_page_of_the_run(self, tmp_path):
        text = results.step_summary(results.summary_message(self.tiers(tmp_path), "", folder=tmp_path))
        assert "\n\n```\n" in text and "\nMost enemies\n 60 FPS" in text and "\n```\n\nLOW" in text and text.count("Most enemies") == 1

    def test_figures_of_a_test_are_compared_and_not_its_frame_rate(self, tmp_path):
        values = find_suspects.measure(self.tiers(tmp_path), {}, tmp_path)
        assert values["metric|limit max60|HIGH · Phone"] == 200 and "fps|limit|HIGH · Phone" not in values

    def test_a_crash_an_anr_and_a_hang_are_counted(self, tmp_path):
        (tmp_path / "plan").mkdir()
        (tmp_path / "plan/crash-0.txt").write_text("F libc : Fatal signal 11 (SIGSEGV), code 1")
        given = suite(("a", "Died", {"message": "The game ended in the step 'x'"}), problems=["Launch 0: the game died", "ANR: 12-24 E ActivityManager: ANR in com.x", "Launch 1: no sign of life for 600 s"])
        found = self.fields(given)
        assert all(f"🔴 {name}: **1**" in found["Stability"] for name in ("Crash", "ANR", "Hang")) and "2 launches" in found["Stability"]
        embed = results.brief_message(given, "", folder=tmp_path)["embeds"][0]
        assert "3 to fix" in embed["title"] and "Fatal signal 11 (SIGSEGV)" in embed["description"] and "(ANR)" in embed["description"]

    def test_a_run_that_did_not_start_has_no_figures(self):
        assert report_stats.fields({"suite": "", "passed": False, "seconds": 0, "devices": [], "plans": [], "problems": ["x"]}, {}, None, report_words.words("en")) == []

    def test_java_crash_names_the_exception(self, tmp_path):
        (tmp_path / "crash-0.txt").write_text("E AndroidRuntime: FATAL EXCEPTION: main\nE AndroidRuntime: java.lang.OutOfMemoryError: no room\n")
        assert report_stats.crash_cause(tmp_path) == "java.lang.OutOfMemoryError: no room"

    def test_usual_needs_builds_with_the_same_tests(self):
        def build(number, fps, **more):
            return {"build": str(number), "values": {"fps|a|d1": fps, "fps|b|d2": fps + 10, **more}}

        now = {"fps|a|d2": 10, "fps|b|d1": 10, "size||": 9}
        history = {"builds": [build(1, 40), build(2, 50), build(3, 60), build(4, 1, **{"fps|c|d1": 1}), build(9, 5)]}
        assert find_suspects.usual(now, "9", history) == {"fps": 55}
        assert find_suspects.usual(now, "9", {"builds": history["builds"][:2]}) == {}
        sizes = {"builds": [{"build": str(number), "values": {"size||": size}} for number, size in enumerate((235, 184, 185))]}
        assert find_suspects.usual({"size||": 197}, "9", sizes) == {"size": 185}, "the build before, not the median"


class TestWords:
    @pytest.mark.parametrize("message, vi", [
        ('Could not tap a perk card: it is covered by Label#label-x "YOUR PERFORMANCE".', "Bot không bấm được **a perk card** vì bị **“YOUR PERFORMANCE”** che mất."),
        ('chapter 7: Could not tap "Continue": it is covered by VisualElement#popup-backdrop.', 'Chapter 7: Bot không bấm được **"Continue"** vì bị `popup-backdrop` che mất.'),
        ("Energy after START: expected 5, got 4", "Energy after START phải là 5, nhưng game ra 4."),
        ("Something new\n  at A.B ()", "Something new"),
        ("", ""),
        (None, ""),
    ])
    def test_what_the_bot_saw_in_plain_words(self, message, vi):
        assert report_words.explain(message, "vi") == vi

    def test_every_sentence_and_word_is_there_in_every_language(self):
        assert all(set(texts) == set(report_words.WORDS) for _, texts in report_words.SENTENCES) and len({frozenset(one) for one in report_words.WORDS.values()}) == 1

    def test_a_test_of_many_chapters_tells_each(self):
        assert report_words.reasons("chapter 1: a\n  stack\nchapter 2: b") == ["Chapter 1: a", "Chapter 2: b"]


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

    def test_drive_comes_before_discord_which_links_to_it(self):
        names = [step.get("name") for step in self.load(".github/workflows/qa-android.yml")["jobs"]["qa"]["steps"]]
        assert names.index("Compare with earlier builds") < names.index("Keep the results in Google Drive") < names.index("Post to Discord")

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
