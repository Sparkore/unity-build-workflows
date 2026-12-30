"""scripts/release/check_store_setup.py: what a game misses before it can go to the stores."""
import base64
import json
import plistlib
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts" / "release"))

import check_store_setup as css  # noqa: E402

APP = "com.studio.game"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def game(tmp_path):
    write(tmp_path / "ProjectSettings/ProjectSettings.asset",
          f"PlayerSettings:\n  applicationIdentifier:\n    Android: {APP}\n    iPhone: {APP}\n  buildNumber:\n    iPhone: 0\n")
    write(tmp_path / "Assets/Settings/Build Profiles/Android_Release.asset",
          "MonoBehaviour:\n  m_ScriptingDefines:\n  - PRODUCTION\n  m_X:\n"
          f"    - line: '|   applicationIdentifier:'\n    - line: '|     Android: {APP}'\n    - line: '|   buildNumber:'\n"
          "    - line: '|     Standalone: ENABLE_DEBUG'\n"   # another platform's defines do not matter
          "    - line: '|   AndroidMinifyRelease: 1'\n        m_DebugSymbolLevel: 2\n        m_DebugSymbolFormat: 7\n")
    write(tmp_path / "Assets/Plugins/Android/mainTemplate.gradle", "    implementation 'com.applovin.mediation:vungle-adapter:7.7.4.0'\n")
    write(tmp_path / "Assets/Plugins/Android/launcherTemplate.gradle",
          "ignoreFrom 'com.applovin.mediation:vungle-adapter'\ndensity {\n    // Unity says false\n    enableSplit true\n}\n")
    write(tmp_path / "Assets/google-services.json", json.dumps(
        {"project_info": {"project_id": "p1"}, "client": [{"client_info": {"android_client_info": {"package_name": APP}}}]}))
    (tmp_path / "Assets/GoogleService-Info.plist").write_bytes(plistlib.dumps({"BUNDLE_ID": APP, "PROJECT_ID": "p1"}))
    write(tmp_path / "Assets/MaxSdk/Resources/AppLovinSettings.asset",
          "  adMobAndroidAppId: ca-app-pub-1234567890123456~1\n  adMobIosAppId: ca-app-pub-1234567890123456~2\n")
    write(tmp_path / "ProjectSettings/AppLovinInternalSettings.json",
          json.dumps({"consentFlowEnabled": True, "consentFlowPrivacyPolicyUrl": "https://studio.com/privacy"}))
    write(tmp_path / "Assets/Resources/IapConfig.asset", f"  googlePlayLicenceKey: {base64.b64encode(b'k' * 294).decode()}\n")
    return tmp_path


def run(game, capsys, *args):
    code = css.main(["--root", str(game), "--app-id", APP, *args])
    return code, capsys.readouterr().out


def test_a_complete_game_misses_nothing(game, capsys):
    code, out = run(game, capsys)
    assert code == 0 and "0 missing, 0 to look at" in out, out


def edit(path, old, new):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


@pytest.mark.parametrize("file,old,new,expected", [
    ("ProjectSettings/ProjectSettings.asset", f"iPhone: {APP}", "iPhone: com.old.game", "iOS app ID in Player Settings: com.old.game"),
    ("Assets/Settings/Build Profiles/Android_Release.asset", f"Android: {APP}", "Android: com.old.game", "build profile Android_Release: com.old.game"),
    ("Assets/Settings/Build Profiles/Android_Release.asset", "- PRODUCTION", "- ENABLE_DEBUG", "ENABLE_DEBUG is set"),
    ("Assets/google-services.json", APP, "com.old.game", "google-services.json for this app"),
    ("Assets/google-services.json", "p1", "p2", "one Firebase project for both platforms"),
    ("Assets/MaxSdk/Resources/AppLovinSettings.asset", "ca-app-pub-1234567890123456~2", "", "AdMob app ID, iOS: empty"),
    ("Assets/MaxSdk/Resources/AppLovinSettings.asset", "ca-app-pub-1234567890123456~1", "ca-app-pub-3940256099942544~1", "AdMob app ID, Android"),
])
def test_each_gap_is_reported(game, capsys, file, old, new, expected):
    edit(game / file, old, new)
    code, out = run(game, capsys)
    assert code == 1 and any(line.startswith("MISSING") and expected in line for line in out.splitlines()), out


RELEASE = "Assets/Settings/Build Profiles/Android_Release.asset"
LAUNCHER = "Assets/Plugins/Android/launcherTemplate.gradle"


@pytest.mark.parametrize("file,old,new,expected", [
    (RELEASE, "AndroidMinifyRelease: 1", "AndroidMinifyRelease: 0", "R8 in build profile Android_Release: off"),
    (RELEASE, "m_DebugSymbolFormat: 7", "m_DebugSymbolFormat: 5", "symbols in the app bundle, Android_Release: off"),
    (RELEASE, "m_DebugSymbolLevel: 2", "m_DebugSymbolLevel: 1", "symbols in the app bundle, Android_Release: off"),
    (LAUNCHER, "enableSplit true", "enableSplit false", "density splits: off"),
    (LAUNCHER, "ignoreFrom", "// nothing", "R8 rules of the MAX Vungle adapter"),
])
def test_play_quality_gaps_are_warnings(game, capsys, file, old, new, expected):
    edit(game / file, old, new)
    code, out = run(game, capsys)
    assert code == 0 and any(line.startswith("warn") and expected in line for line in out.splitlines()), out


def test_player_settings_count_when_the_profile_has_no_own_ones(game, capsys):
    edit(game / RELEASE, "AndroidMinifyRelease: 1", "x: 1")
    edit(game / "ProjectSettings/ProjectSettings.asset", "  buildNumber:", "  AndroidMinifyRelease: 1\n  buildNumber:")
    assert "0 to look at" in run(game, capsys)[1]


def test_a_missing_licence_key_is_reported(game, capsys):
    write(game / "Assets/Resources/IapConfig.asset", "  googlePlayLicenceKey: \n")
    assert run(game, capsys)[0] == 1


def test_one_platform_only(game, capsys):
    (game / "Assets/GoogleService-Info.plist").unlink()
    assert run(game, capsys, "--platforms", "Android")[0] == 0


def test_store_keys_in_the_repository_scope_are_questioned():
    def names(kind, repo, environment=None):
        if kind == "variable":
            return {"IOS_APP_ID"} if environment else set()
        return {"APP_STORE_CONNECT_KEY_ID"} if environment else set(css.SECRETS["iOS"]) - {"IOS_DISTRIBUTION_CERTIFICATE_PASSWORD"}

    rows = {what: level for level, what, _ in css.check_github("o/r", "production", ["iOS"], names)}
    assert rows["secret APP_STORE_CONNECT_KEY_ID"] == css.OK
    assert rows["secret APP_STORE_CONNECT_PRIVATE_KEY"] == css.WARN
    assert rows["secret IOS_DISTRIBUTION_CERTIFICATE_PASSWORD"] == css.MISSING
    assert rows["variable IOS_APP_ID"] == css.OK


def test_not_a_unity_project_is_a_usage_error(tmp_path):
    with pytest.raises(SystemExit) as exc:
        css.main(["--root", str(tmp_path), "--app-id", APP])
    assert exc.value.code == 2
