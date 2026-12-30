"""scripts/android/check_play_quality.py: will Google Play show an optimisation warning for this bundle?"""
import json
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "android"))

import check_play_quality as cpq  # noqa: E402


def message(number, body):
    return bytes([number << 3 | 2, len(body)]) + body


def config(*dimensions):
    """BundleConfig.pb with (dimension, negate) entries, next to fields the check must skip."""
    entries = b"".join(message(1, bytes([0x08, value]) + (b"\x10\x01" if negate else b"")) for value, negate in dimensions)
    return message(1, message(2, b"1.18.1")) + message(2, message(1, entries) + message(2, b""))


def bundle(path, stats=(60, 60, 60), symbols=True, bundle_config=config((2, False), (3, True)), dex=b"x"):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        out.writestr("BundleConfig.pb", bundle_config)
        out.writestr("base/dex/classes.dex", dex)
        out.writestr("base/lib/arm64-v8a/libil2cpp.so", b"x")
        if stats:
            keys = ("noOptimizationPercentage", "noObfuscationPercentage", "noShrinkingPercentage")
            out.writestr(cpq.R8_JSON, json.dumps({"stats": dict(zip(keys, stats))}))
        if symbols:
            out.writestr(cpq.SYMBOLS + "arm64-v8a/libil2cpp.so.sym", b"x")
    return path


def gaps(path):
    return [what for good, what, _ in cpq.check(path) if not good]


@pytest.mark.parametrize("change,expected", [
    ({}, []),
    ({"stats": (75, 75, 75)}, []),                                      # exactly 25%
    ({"stats": (86, 85, 80)}, ["R8 optimisation", "R8 obfuscation", "R8 shrinking"]),
    ({"stats": (60, 81.3, 60)}, ["R8 obfuscation"]),
    ({"symbols": False}, ["native debug symbols"]),
    ({"bundle_config": config((2, True), (3, True))}, ["density splits"]),
    ({"bundle_config": config((3, True))}, []),                         # bundletool's default is on
    ({"stats": None}, []),                                              # a small game may leave R8 off
    ({"stats": None, "dex": bytes(51_000_000)}, ["R8"]),
])
def test_gaps(tmp_path, change, expected):
    assert gaps(bundle(tmp_path / "g.aab", **change)) == expected


def test_a_gap_warns_and_never_fails_the_build(tmp_path, capsys, monkeypatch):
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert cpq.main(["--artifact", str(bundle(tmp_path / "g.aab", stats=(86, 85, 80)))]) == 0
    assert "::warning title=Google Play quality::R8 optimisation: 14.0%" in capsys.readouterr().out
    assert "| R8 obfuscation | ⚠️ | 15.0%" in summary.read_text(encoding="utf-8")


def test_an_apk_is_skipped_and_a_broken_bundle_only_warns(tmp_path, capsys):
    (tmp_path / "g.aab").write_bytes(b"no zip")
    assert cpq.main(["--artifact", str(tmp_path / "g.apk")]) == 0
    assert "::warning" not in capsys.readouterr().out
    assert cpq.main(["--artifact", str(tmp_path / "g.aab")]) == 0
    assert "::warning::Google Play quality not checked" in capsys.readouterr().out


def test_the_build_job_runs_it_for_app_bundles():
    text = (REPO_ROOT / ".github/workflows/reusable-build-platform.yml").read_text(encoding="utf-8")
    step = text.split("- name: Check Google Play quality", 1)[1].split("- name:", 1)[0]
    assert "check_play_quality.py" in step and "'.aab'" in step and "continue-on-error: true" in step
