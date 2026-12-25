"""content-plan.yml and serve-content.yml: is there new data to publish, and what the hub is asked to serve."""
import importlib.util
import io
import json
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def script(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts/content" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


planner, server = script("plan_data"), script("serve_content")
SHA = "a" * 40


class TestPlan:
    def read(self, **versions):
        return lambda platform, version: {"gitSha": SHA} if version in versions.get(platform, ()) else None

    def test_same_data_is_served_again(self):
        reason, versions = planner.plan(["Android", "iOS"], "Game", "0.0.2", self.read(Android=["0.0.2.1", "0.0.2.4"], iOS=["0.0.2.4"]), same=lambda *_: True)
        assert versions == {"data-Android": "0.0.2.4", "data-iOS": "0.0.2.4"} and "same" in reason

    @pytest.mark.parametrize("ios, same, why", [([], True, "has no data"), (["0.0.2.3"], True, "different versions"), (["0.0.2.4"], False, "changed")])
    def test_new_data_is_published(self, ios, same, why):
        reason, versions = planner.plan(["Android", "iOS"], "Game", "0.0.2", self.read(Android=["0.0.2.4"], iOS=ios), same=lambda *_: same)
        assert versions is None and why in reason

    def test_newest_is_found_behind_a_hole(self):
        assert planner.newest(lambda version: {} | {"v": 1} if version in ("1.2", "1.11") else None, "1")[0] == "1.11"

    @pytest.mark.parametrize("folder, path", [("Game", "Game/Data/1"), (".", "Data/1")])
    def test_compares_the_data_files(self, monkeypatch, folder, path):
        monkeypatch.setenv("DATA_PATHS", "Data/{version}\n\n")
        calls = []

        def run(command):
            calls.append(command)
            return type("Done", (), {"returncode": 0})

        assert planner.is_same(folder, SHA, planner.data_files("1"), run) and calls[-1][-1] == path and calls[-1][-2] == "--"
        assert not planner.is_same(folder, "main; rm", [], run)

    def test_storage_that_cannot_be_read_is_not_taken_for_empty(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError(request.full_url, 403, "no", {}, io.BytesIO())

        with pytest.raises(RuntimeError):
            planner.read_report(["https://cdn"], "game", "Android", "1.1", opener)

    @pytest.mark.parametrize("platforms", ["Android,iOS", "Android + iOS"])
    def test_writes_the_outputs(self, monkeypatch, tmp_path, platforms):
        settings = tmp_path / planner.SETTINGS
        settings.parent.mkdir(parents=True)
        settings.write_text("  currentBlueprintVersion: 0.0.2\n", encoding="utf-8")
        seen = []
        monkeypatch.setattr(planner, "plan", lambda names, *_: seen.append(names) or ("x", {"data-iOS": "1"}) if platforms == "Android,iOS" else ("x", None))
        for name, value in {"UNITY_PROJECT": str(tmp_path), "CONTENT_TARGETS": '[{"public_base_url": "https://cdn"}]', "CONTENT_PROJECT": "game", "PLATFORMS": platforms, "GITHUB_OUTPUT": str(tmp_path / "out")}.items():
            monkeypatch.setenv(name, value)
        monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
        assert planner.main() == 0
        out = (tmp_path / "out").read_text()
        assert out == 'versions={"data-iOS": "1"}\n' and seen == [["Android", "iOS"]] if platforms == "Android,iOS" else out.startswith("release-id=d-")


class TestServe:
    def test_versions_of_both_sources_go_in_one_request(self):
        sent = []

        def opener(request, timeout):
            sent.append(request)
            return io.BytesIO(json.dumps({"data": {"results": []}}).encode())

        versions = server.parse_versions('{"assets-iOS": "0.11"}', "", '{"data-Android": "0.0.2.4"}')
        assert server.request_serve("https://hub", "secret", "staging", versions, opener) == []
        assert json.loads(sent[0].data) == {"serve": {"env": "staging", "versions": [
            {"kind": "assets", "platform": "iOS", "version": "0.11"}, {"kind": "data", "platform": "Android", "version": "0.0.2.4"}]}}

    def test_a_refused_version_fails_and_a_kept_one_does_not(self):
        line = {"kind": "data", "platform": "iOS", "version": "1"}
        text, ok = server.report("dev", [{**line, "status": "served"}, {**line, "status": "kept", "message": "a newer one is served"}])
        assert ok and "the copy in the app" in text and "a newer one is served" in text
        assert not server.report("dev", [{**line, "status": "refused"}])[1]

    def test_the_answer_of_the_hub_is_shown(self):
        def opener(request, timeout):
            raise urllib.error.HTTPError("u", 403, "no", {}, io.BytesIO(b"not in prod"))

        with pytest.raises(RuntimeError, match="403: not in prod"):
            server.request_serve("https://hub", "t", "prod", [], opener)
