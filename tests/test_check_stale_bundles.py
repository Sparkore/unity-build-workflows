"""scripts/build/check_stale_bundles.py: does the app carry bundles of earlier builds?"""
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "build"))

import check_stale_bundles as csb  # noqa: E402

UI = "rc/game/Android/bundles/ui_new.bundle"
OLD = "rc/game/Android/bundles/ui_old.bundle"
FONT = "aa/Android/font.bundle"


@pytest.fixture
def project(tmp_path):
    for path in ("Assets/StreamingAssets/" + UI, "Library/com.unity.addressables/aa/Android/Android/font.bundle"):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_bytes(b"x")
    return tmp_path


def app(path, prefix, *names):
    with zipfile.ZipFile(path, "w") as out:
        for name in names:
            out.writestr(prefix + name, b"12345")
    return path


@pytest.mark.parametrize("name,prefix", [
    ("g.apk", "assets/"), ("g.aab", "base/assets/"), ("g.ipa", "Payload/Game.app/Data/Raw/"),
])
def test_finds_the_bundles_this_build_did_not_make(project, name, prefix):
    artifact = app(project / name, prefix, UI, OLD, FONT, "aa/Android/font_old.bundle", "aa/catalog.bin")
    assert csb.stale(artifact, project) == ([(OLD, 5), ("aa/Android/font_old.bundle", 5)], 4)


def test_a_stale_bundle_fails_and_a_clean_app_passes(project, capsys, monkeypatch):
    summary = project / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    clean = app(project / "a.apk", "assets/", UI, FONT)
    assert csb.main(["--artifact", str(clean), "--project-path", str(project)]) == 0
    assert "none of an earlier build" in capsys.readouterr().out and not summary.exists()

    dirty = app(project / "b.apk", "assets/", UI, OLD)
    assert csb.main(["--artifact", str(dirty), "--project-path", str(project)]) == 1
    assert "::error title=Bundles of earlier builds::The app carries 1 of 2 bundles" in capsys.readouterr().out
    assert OLD in summary.read_text(encoding="utf-8")


def test_without_a_source_nothing_is_checked(tmp_path, capsys):
    artifact = app(tmp_path / "g.apk", "assets/", UI, FONT)
    assert csb.main(["--artifact", str(artifact), "--project-path", str(tmp_path)]) == 0
    (tmp_path / "g.aab").write_bytes(b"no zip")
    assert csb.main(["--artifact", str(tmp_path / "g.aab"), "--project-path", str(tmp_path)]) == 0
    assert "::warning::Bundles of earlier builds not checked" in capsys.readouterr().out


def test_the_build_job_runs_it_after_the_delivery():
    text = (REPO_ROOT / ".github/workflows/reusable-build-platform.yml").read_text(encoding="utf-8")
    before, after = text.split("- name: Check for bundles of earlier builds", 1)
    step = after.split("- name:", 1)[0]
    assert "- name: Deliver the build" in before
    assert "check_stale_bundles.py" in step and "continue-on-error" not in step
