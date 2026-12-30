"""Release / Android can promote a build that is already on Google Play.

With ARTIFACT_STORAGE=firebase, Build / Release uploads the AAB straight to the
internal track and leaves no GitHub artifact. `binary-source: google-play` picks
the build by versionCode instead. Both store pipelines can also keep their keys
in one GitHub Environment and stop after one phase.
"""
import json
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "android"))

import find_play_build as fpb  # noqa: E402

ANDROID = REPO_ROOT / ".github/workflows/pipeline-android-release.yml"
IOS = REPO_ROOT / ".github/workflows/pipeline-ios-release.yml"
PHASES = ["internal-testing", "external-testing", "production-release"]


def load(path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def jobs(path=ANDROID):
    return load(path)["jobs"]


def step(job, name):
    return next(s for s in jobs()[job]["steps"] if s.get("name") == name)


# ── job graph ──────────────────────────────────────────────────────────────

def test_exactly_one_verify_job_runs_per_source():
    assert jobs()["verify-artifact"]["if"] == "inputs.binary-source != 'google-play'"
    assert jobs()["verify-play-build"]["if"] == "inputs.binary-source == 'google-play'"
    assert load(ANDROID)[True]["workflow_call"]["inputs"]["binary-source"]["default"] == "github"


def test_every_downstream_job_accepts_either_verification():
    for name in ["release-notes"] + PHASES:
        job = jobs()[name]
        assert {"verify-artifact", "verify-play-build"} <= set(job["needs"]), name
        assert "(needs.verify-artifact.result == 'success' || needs.verify-play-build.result == 'success')" in job["if"], name
    assert jobs()["validate-aab"]["needs"] == ["verify-artifact"], "no AAB to validate"
    assert "verify-play-build" in jobs()["report"]["needs"]


def test_nothing_is_downloaded_or_uploaded_for_a_play_build():
    for name in ("Verify release artifact", "Upload to internal track", "Download release notes", "Install dependencies"):
        assert step("internal-testing", name)["if"] == "inputs.binary-source != 'google-play'", name
    assert step("production-release", "Verify release artifact")["if"] == "inputs.binary-source != 'google-play'"


def test_promotion_names_the_versioncode_that_was_asked_for():
    for job, name in (("external-testing", "Promote to alpha track"), ("production-release", "Promote to production")):
        assert step(job, name)["with"]["version-code"] == \
            "${{ inputs.binary-source == 'google-play' && inputs.build-number || '' }}"
    lane = (REPO_ROOT / "fastlane/Fastfile").read_text(encoding="utf-8").split("lane :promote_track")[1].split("\n  end")[0]
    assert "version_code:" in lane


# ── both stores ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("path,verify", [(ANDROID, "verify-play-build"), (IOS, "verify-asc-build")])
def test_one_environment_can_hold_every_store_key(path, verify):
    all_jobs = jobs(path)
    assert all_jobs[verify]["environment"] == "${{ inputs.store-environment }}"
    assert all_jobs["internal-testing"]["environment"] == "${{ inputs.store-environment || 'internal-testing' }}"
    assert all_jobs["external-testing"]["environment"] == "${{ inputs.store-environment || 'external-testing' }}"
    assert all_jobs["production-release"]["environment"] == "production"


@pytest.mark.parametrize("path", [ANDROID, IOS])
def test_a_run_can_stop_after_one_phase(path):
    all_jobs = jobs(path)
    assert "inputs.end-phase != 'internal'" in all_jobs["external-testing"]["if"]
    assert "inputs.end-phase == 'production'" in all_jobs["production-release"]["if"]
    assert load(path)[True]["workflow_call"]["inputs"]["end-phase"]["default"] == "production"


@pytest.mark.parametrize("path", [ANDROID, IOS])
def test_every_job_can_run_on_the_own_runner(path):
    for name, job in jobs(path).items():
        assert "inputs.light-runner-labels || vars.LIGHT_RUNNER_LABELS" in job["runs-on"], name


def test_store_actions_set_ruby_up_for_self_hosted_runners_too():
    for name in ("google-play-promote", "ios-asc-submit-review", "ios-asc-existing-build", "ios-testflight"):
        text = (REPO_ROOT / f".github/actions/{name}/action.yml").read_text(encoding="utf-8")
        assert "ruby/setup-ruby" not in text and "actions/setup-fastlane" in text, name


# ── find_play_build.py ─────────────────────────────────────────────────────

class Call:
    def __init__(self, value):
        self.value = value

    def execute(self):
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


class Service:
    def __init__(self, tracks):
        self.data, self.deleted = tracks, 0

    def edits(self):
        return self

    def tracks(self):
        return self

    def insert(self, packageName):
        return Call({"id": "e1"})

    def delete(self, packageName, editId):
        self.deleted += 1
        return Call({})

    def get(self, packageName, editId, track):
        value = self.data.get(track, Exception("404 not found"))
        return Call(value if isinstance(value, Exception) else {"releases": value})


def release(*codes, name="0.0.1", status="completed"):
    return {"versionCodes": [str(c) for c in codes], "name": name, "status": status}


def run(monkeypatch, tmp_path, tracks, *args):
    service, out = Service(tracks), tmp_path / "out"
    discovery = type(sys)("googleapiclient.discovery")
    discovery.build = lambda *a, **k: service
    monkeypatch.setitem(sys.modules, "googleapiclient", type(sys)("googleapiclient"))
    monkeypatch.setitem(sys.modules, "googleapiclient.discovery", discovery)
    monkeypatch.setattr(fpb, "load_credentials", lambda raw: json.loads(raw))
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "{}")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    code = fpb.main(["--package-name", "com.x.y", *args])
    return code, out.read_text() if out.exists() else "", service


def test_finds_the_build_and_leaves_no_edit_open(monkeypatch, tmp_path):
    code, out, service = run(monkeypatch, tmp_path, {"internal": [release(11)]}, "--build-number", "11")
    assert (code, out, service.deleted) == (0, "track=internal\n", 1)


def test_the_track_furthest_along_wins(monkeypatch, tmp_path):
    tracks = {"internal": [release(11)], "alpha": [release(11)], "production": [release(9)]}
    assert run(monkeypatch, tmp_path, tracks, "--build-number", "11")[1] == "track=alpha\n"


def test_another_versioncode_is_refused(monkeypatch, tmp_path, capsys):
    code, out, _ = run(monkeypatch, tmp_path, {"internal": [release(11)]}, "--build-number", "1")
    assert code == 1 and out == "" and "on no testing track" in capsys.readouterr().err


def test_an_unreadable_store_is_refused(monkeypatch, tmp_path):
    code, out, service = run(monkeypatch, tmp_path, {"alpha": Exception("500 backend")}, "--build-number", "11")
    assert code == 1 and out == "" and service.deleted == 1


def test_a_different_version_name_is_only_a_warning(monkeypatch, tmp_path, capsys):
    code, *_ = run(monkeypatch, tmp_path, {"internal": [release(11)]}, "--build-number", "11", "--build-version", "0.0.2")
    assert code == 0 and "::warning::" in capsys.readouterr().out


@pytest.mark.parametrize("number", ["", "abc", "0", "-3"])
def test_a_bad_build_number_is_a_usage_error(monkeypatch, tmp_path, number):
    assert run(monkeypatch, tmp_path, {}, f"--build-number={number}")[0] == 2
