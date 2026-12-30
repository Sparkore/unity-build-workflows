"""scripts/build/run_unity_player.sh -- the one Unity command line of the
native lanes (self-hosted macOS / Windows, the Addressables pre-step, and the
Windows docker lane's container)."""
import os
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "build" / "run_unity_player.sh"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="runs a POSIX stand-in for the editor")


@pytest.fixture
def editor(tmp_path):
    """A stand-in Unity that records its argv and the PlayerBuilder env."""
    record = tmp_path / "record"
    fake = tmp_path / "Unity"
    fake.write_text(
        "#!/bin/sh\n"
        f'printf "%s\n" "$@" > "{record}.argv"\n'
        f'printf "BUILD_OUTPUT_DIR=%s\nANDROID_APP_BUNDLE=%s\nBUILD_NUMBER=%s\n" '
        f'"$BUILD_OUTPUT_DIR" "${{ANDROID_APP_BUNDLE:-}}" "$BUILD_NUMBER" > "{record}.env"\n'
        'exit "${FAKE_EXIT:-0}"\n')
    fake.chmod(0o755)
    return fake, record


def run(editor, *args, **env):
    fake, record = editor
    full = dict(os.environ, UNITY_EDITOR=str(fake), **env)
    r = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=full)
    argv = Path(f"{record}.argv").read_text().splitlines() if Path(f"{record}.argv").exists() else []
    envs = dict(l.split("=", 1) for l in Path(f"{record}.env").read_text().splitlines()) \
        if Path(f"{record}.env").exists() else {}
    return r, argv, envs


@pytest.mark.parametrize("platform,target", [
    ("Android", "Android"), ("WebGL", "WebGL"), ("Windows64", "StandaloneWindows64"),
    ("Linux64", "StandaloneLinux64"), ("iOS", "iOS"),
])
def test_maps_the_platform_to_its_build_target(editor, platform, target):
    r, argv, _ = run(editor, "--platform", platform, "--project", "proj", "--host-os", "darwin")
    assert r.returncode == 0, r.stdout + r.stderr
    assert argv[argv.index("-buildTarget") + 1] == target
    assert argv[argv.index("-projectPath") + 1] == "proj"


def test_linux_server_adds_the_subtarget(editor):
    _, argv, _ = run(editor, "--platform", "LinuxServer", "--project", "p")
    assert argv[-2:] == ["-standaloneBuildSubtarget", "Server"]


def test_build_method_precedence(editor):
    _, argv, _ = run(editor, "--platform", "Android", "--project", "p",
                     "--build-method", "", "--player-method", "Toolkit.PlayerBuilder.Build")
    assert argv[argv.index("-executeMethod") + 1] == "Toolkit.PlayerBuilder.Build"
    _, argv, _ = run(editor, "--platform", "Android", "--project", "p",
                     "--build-method", "Mine.Build", "--player-method", "Toolkit.PlayerBuilder.Build")
    assert argv[argv.index("-executeMethod") + 1] == "Mine.Build"
    _, argv, _ = run(editor, "--platform", "Android", "--project", "p")
    assert argv[argv.index("-executeMethod") + 1] == "PlayerBuilder.Build"


def test_player_builder_contract_env(editor):
    _, _, envs = run(editor, "--platform", "Android", "--project", "p",
                     "--android-export-type", "aab", BUILD_NUMBER="467")
    assert envs == {"BUILD_OUTPUT_DIR": "build", "ANDROID_APP_BUNDLE": "1", "BUILD_NUMBER": "467"}
    _, _, envs = run(editor, "--platform", "Android", "--project", "p",
                     "--android-export-type", "apk", ANDROID_APP_BUNDLE="1")
    assert envs["ANDROID_APP_BUNDLE"] == "", "an inherited flag must not turn an APK build into an AAB"


def test_the_unity_mcp_plugin_is_off_unless_the_caller_turns_it_on(tmp_path):
    fake, seen = tmp_path / "Unity", tmp_path / "seen"
    fake.write_text(f'#!/bin/sh\nprintf "%s" "$UNITY_MCP_DISABLE" > "{seen}"\n')
    fake.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if k != "UNITY_MCP_DISABLE"}
    for extra, expected in (({}, "1"), ({"UNITY_MCP_DISABLE": "0"}, "0")):
        subprocess.run(["bash", str(SCRIPT), "--platform", "Android", "--project", "p"],
                       capture_output=True, text=True, cwd=tmp_path, check=True,
                       env=dict(env, UNITY_EDITOR=str(fake), **extra))
        assert seen.read_text() == expected


@pytest.mark.parametrize("host,extra,expected", [
    ("windows", {}, True), ("windows", {"UNITY_FAST_CORES": "0"}, False), ("darwin", {}, False)])
def test_fast_cores_helper_runs_on_windows_only(tmp_path, host, extra, expected):
    """A stand-in python3 records its call; a helper that fails must not fail the build."""
    seen, bin_dir = tmp_path / "seen", tmp_path / "bin"
    bin_dir.mkdir()
    for path, body in ((bin_dir / "python3", f'echo "$@" > "{seen}"; exit 1'), (tmp_path / "Unity", "sleep 1; exit 0")):
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o755)
    r = subprocess.run(["bash", str(SCRIPT), "--platform", "Android", "--project", "p", "--host-os", host],
                       capture_output=True, text=True, cwd=tmp_path,
                       env=dict(os.environ, UNITY_EDITOR=str(tmp_path / "Unity"),
                                PATH=f"{bin_dir}:{os.environ['PATH']}", **extra))
    assert r.returncode == 0, r.stdout + r.stderr
    assert seen.exists() is expected
    if expected:
        assert "use_fast_cores.py --editor" in seen.read_text()


def test_addressables_only(editor):
    _, argv, _ = run(editor, "--addressables-only", "--platform", "Android", "--project", "p",
                     "--addressables-method", "Toolkit.AddressableBuilder.Build", "--log-file", "pre.log")
    assert "-buildTarget" not in argv
    assert argv[argv.index("-executeMethod") + 1] == "Toolkit.AddressableBuilder.Build"
    assert argv[argv.index("-logFile") + 1] == "pre.log"
    _, argv, _ = run(editor, "--platform", "Addressables", "--project", "p")
    assert argv[argv.index("-executeMethod") + 1] == "AddressableBuilder.Build"


def test_unity_exit_code_is_the_scripts(editor):
    r, _, _ = run(editor, "--platform", "Android", "--project", "p", FAKE_EXIT="1")
    assert r.returncode == 1


@pytest.mark.parametrize("args,message", [
    (["--platform", "iOS", "--project", "p", "--host-os", "windows"], "macOS runner"),
    (["--platform", "Switch", "--project", "p"], "Unsupported platform"),
])
def test_lane_errors_are_annotated(editor, args, message):
    r, argv, _ = run(editor, *args)
    assert r.returncode == 2 and argv == []
    assert "::error::" in r.stdout and message in r.stdout


def test_missing_editor_is_reported(tmp_path):
    r = subprocess.run(["bash", str(SCRIPT), "--platform", "Android", "--project", "p"],
                       capture_output=True, text=True, env={**os.environ, "UNITY_EDITOR": ""})
    assert r.returncode == 2
    assert "Unity preflight did not provide an editor executable" in r.stdout


# ── --tests: the native test lanes run the same script ─────────────────────

@pytest.fixture
def test_editor(tmp_path):
    """A stand-in Unity that appends one argv line per run, and fails on PlayMode."""
    calls = tmp_path / "calls"
    fake = tmp_path / "UnityTests"
    fake.write_text(
        "#!/bin/sh\n"
        f'echo "$*" >> "{calls}"\n'
        'case "$*" in *PlayMode*) exit 2 ;; esac\n'
        "exit 0\n")
    fake.chmod(0o755)
    return fake, calls


def test_all_runs_editmode_then_playmode_and_never_fails_the_step(test_editor, tmp_path):
    fake, calls = test_editor
    r = subprocess.run(["bash", str(SCRIPT), "--tests", "All", "--project", "proj",
                        "--editor", str(fake), "--results-dir", str(tmp_path / "res")],
                       capture_output=True, text=True, cwd=tmp_path)
    # The verdict is the parsed results.xml; Unity's exit code is a warning.
    assert r.returncode == 0, r.stdout + r.stderr
    assert "::warning::PlayMode tests exited with code 2" in r.stdout
    lines = calls.read_text().splitlines()
    assert [l.split("-testPlatform ")[1].split()[0] for l in lines] == ["EditMode", "PlayMode"]
    assert f"-testResults {tmp_path / 'res'}/EditMode/results.xml" in lines[0]
    assert "-runTests" in lines[0] and "-quit" not in lines[0]
    assert (tmp_path / "res" / "PlayMode").is_dir()


@pytest.mark.parametrize("host,env,graphics", [
    ("windows", {}, True), ("linux", {}, False), ("darwin", {}, False),
    ("windows", {"UNITY_TEST_GRAPHICS": "0"}, False), ("linux", {"UNITY_TEST_GRAPHICS": "1"}, True)])
def test_tests_keep_the_graphics_device_on_windows(test_editor, tmp_path, host, env, graphics):
    """Tests that draw failed on the Windows runner under -nographics."""
    fake, calls = test_editor
    subprocess.run(["bash", str(SCRIPT), "--tests", "EditMode", "--project", "p", "--host-os", host,
                    "--editor", str(fake)], capture_output=True, text=True, cwd=tmp_path, check=True,
                   env=dict(os.environ, UNITY_FAST_CORES="0", **env))
    assert ("-nographics" not in calls.read_text()) is graphics


def test_failed_tests_are_listed_by_name(tmp_path):
    results = tmp_path / "results.xml"
    results.write_text(
        '<test-run total="3" passed="1" failed="2">\n'
        '<test-suite name="S" fullname="Not.A.Test" result="Failed">\n'
        '<test-case id="1" name="A" fullname="Game.S.A" result="Passed"/>\n'
        '<test-case id="2" name="B" fullname="Game.S.B(&quot;x&quot;,List&lt;int&gt;)" classname="S" result="Failed" asserts="0">\n'
        '<failure/></test-case><test-case id="3" name="C" fullname="Game.S.C" result="Failed"/>\n'
        '</test-suite></test-run>\n')
    script = SCRIPT.parent / "list_failed_tests.sh"
    r = subprocess.run(["bash", str(script), str(results)], capture_output=True, text=True, check=True)
    assert r.stdout.splitlines() == ['Game.S.B("x",List<int>)', "Game.S.C"]


def test_a_crash_without_results_fails_the_step_after_the_other_mode_ran(tmp_path):
    fake = tmp_path / "UnityCrash"
    fake.write_text(
        "#!/bin/sh\n"
        'case "$*" in *EditMode*) exit 139 ;; esac\n'
        "exit 0\n")
    fake.chmod(0o755)
    r = subprocess.run(["bash", str(SCRIPT), "--tests", "All", "--project", "p",
                        "--editor", str(fake), "--results-dir", str(tmp_path / "res")],
                       capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 1
    assert "Unity EditMode tests did not finish" in r.stdout
    assert "Running Unity PlayMode tests..." in r.stdout


def test_a_relative_results_dir_is_made_absolute(test_editor, tmp_path):
    fake, calls = test_editor
    subprocess.run(["bash", str(SCRIPT), "--tests", "EditMode", "--project", "p",
                    "--editor", str(fake)], capture_output=True, text=True, cwd=tmp_path)
    assert f"-testResults {tmp_path}/test-results/EditMode/results.xml" in calls.read_text()


def test_an_unknown_test_mode_is_a_usage_error(test_editor, tmp_path):
    fake, _ = test_editor
    r = subprocess.run(["bash", str(SCRIPT), "--tests", "Everything", "--project", "p",
                        "--editor", str(fake)], capture_output=True, text=True, cwd=tmp_path)
    assert r.returncode == 2 and "--tests takes EditMode, PlayMode or All" in r.stdout


# ── The Unity log reaches the step output while Unity runs ─────────────────

@pytest.fixture
def logging_editor(tmp_path):
    """A stand-in Unity that writes to its -logFile over a moment, as the
    real editor does (nothing on stdout)."""
    fake = tmp_path / "UnityLogs"
    fake.write_text(
        "#!/bin/sh\n"
        'log=""; prev=""\n'
        'for a in "$@"; do [ "$prev" = "-logFile" ] && log="$a"; prev="$a"; done\n'
        'echo "[unity] starting build" >> "$log"; sleep 1\n'
        'echo "[PlayerBuilder] result=Succeeded" >> "$log"\n'
        'exit "${FAKE_EXIT:-0}"\n')
    fake.chmod(0o755)
    return fake


def _run_logged(fake, tmp_path, **env):
    full = dict(os.environ, UNITY_EDITOR=str(fake), **env)
    return subprocess.run(["bash", str(SCRIPT), "--platform", "Android", "--project", "p",
                           "--log-file", "Editor.log"],
                          capture_output=True, text=True, env=full, cwd=tmp_path, timeout=60)


def test_the_unity_log_is_streamed_into_the_step_output(logging_editor, tmp_path):
    """The step showed only "Unity binary: ..." for a 15-minute build."""
    r = _run_logged(logging_editor, tmp_path)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "[unity] starting build" in r.stdout
    assert "[PlayerBuilder] result=Succeeded" in r.stdout
    # The file is still written for the parse / upload steps.
    assert "result=Succeeded" in (tmp_path / "Editor.log").read_text()


def test_a_log_from_an_earlier_run_is_not_replayed(logging_editor, tmp_path):
    (tmp_path / "Editor.log").write_text("[old] previous build\n")
    r = _run_logged(logging_editor, tmp_path)
    assert "[old] previous build" not in r.stdout
    assert "[old] previous build" not in (tmp_path / "Editor.log").read_text()


def test_streaming_keeps_unitys_exit_code(logging_editor, tmp_path):
    r = _run_logged(logging_editor, tmp_path, FAKE_EXIT="1")
    assert r.returncode == 1
    assert "[PlayerBuilder] result=Succeeded" in r.stdout


def test_streaming_can_be_turned_off(logging_editor, tmp_path):
    r = _run_logged(logging_editor, tmp_path, UNITY_LOG_STREAM="0")
    assert r.returncode == 0
    assert "[unity] starting build" not in r.stdout
    assert "starting build" in (tmp_path / "Editor.log").read_text()
