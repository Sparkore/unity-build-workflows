#!/usr/bin/env python3
"""
check_store_setup.py
What does this Unity game still miss before Build / Release can ship it to the stores?

Reads the project's files and, with --repo, the names of the GitHub secrets and
variables. It changes nothing, contacts no store and never prints a value of a
secret. Products are compared with the stores by scripts/iap/sync_iap_products.py.

    python3 check_store_setup.py --root MyGame --app-id com.company.game --repo Org/Game

Standard library only, so it also runs on a developer's PC. --repo needs `gh`.
Exit 0 = nothing missing, 1 = something is missing, 2 = usage error.
"""

import argparse
import base64
import json
import plistlib
import re
import subprocess
import sys
from pathlib import Path

OK, MISSING, WARN = "ok", "missing", "warn"
MARK = {OK: "ok     ", MISSING: "MISSING", WARN: "warn   "}
TEST_ADMOB = "ca-app-pub-3940256099942544"      # Google's sample account

SECRETS = {
    "Android": ["ANDROID_KEYSTORE_BASE64", "ANDROID_KEYSTORE_PASS", "ANDROID_KEY_ALIAS", "ANDROID_KEY_PASS",
                "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON"],
    "iOS": ["IOS_DISTRIBUTION_CERTIFICATE_BASE64", "IOS_DISTRIBUTION_CERTIFICATE_PASSWORD",
            "IOS_PROVISIONING_PROFILE_BASE64", "APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_PRIVATE_KEY"],
}
# Store keys belong to one store account. In the repository scope they may be another account's.
STORE_BOUND = {"GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "IOS_DISTRIBUTION_CERTIFICATE_BASE64",
               "IOS_PROVISIONING_PROFILE_BASE64", "APP_STORE_CONNECT_KEY_ID", "APP_STORE_CONNECT_PRIVATE_KEY"}
VARIABLES = {"Android": ["ANDROID_PACKAGE_NAME"], "iOS": ["IOS_APP_ID"]}


def read(path):
    return path.read_text(encoding="utf-8-sig", errors="replace") if path.is_file() else ""


def field(text, name):
    match = re.search(rf"(?m)^\s*{re.escape(name)}:[ \t]*(.*?)\s*$", text)
    return match.group(1).strip("'\"") if match else ""


def section(text, name):
    """The `key: value` lines under `name:` in Unity YAML (also inside a build profile's quoted lines)."""
    lines = [re.sub(r"^\s*- line: '\| ?(.*)'\s*$", r"\1", line) for line in text.splitlines()]
    for i, line in enumerate(lines):
        if line.strip() == f"{name}:":
            indent, values = len(line) - len(line.lstrip()), {}
            for child in lines[i + 1:]:
                match = re.match(r"^(\s*)(\w+): ?(.*)$", child)
                if not match or len(match.group(1)) <= indent:
                    break
                values[match.group(2)] = match.group(3).strip()
            return values
    return {}


def one(root, pattern):
    return next((p for p in sorted(root.glob(pattern)) if "Library" not in p.parts), None)


def check_identity(root, app_id, platforms):
    ids = section(read(root / "ProjectSettings/ProjectSettings.asset"), "applicationIdentifier")
    for platform, key in (("Android", "Android"), ("iOS", "iPhone")):
        if platform in platforms:
            got = ids.get(key, "")
            yield (OK if got == app_id else MISSING, f"{platform} app ID in Player Settings", got or "empty")
    for path in sorted((root / "Assets").rglob("*.asset")):
        if "Build Profiles" not in path.parts:
            continue
        text = read(path)
        own = section(text, "applicationIdentifier")
        for platform, key in (("Android", "Android"), ("iOS", "iPhone")):
            if platform in platforms and own.get(key) and own[key] != app_id and path.stem.lower().startswith(platform.lower()):
                level = MISSING if "release" in path.stem.lower() else WARN
                yield level, f"app ID in build profile {path.stem}", own[key]
        defines = re.search(r"(?m)^\s*m_ScriptingDefines:\n((?:[ \t]*- .*\n)*)", text)
        if "release" in path.stem.lower() and defines and "ENABLE_DEBUG" in defines.group(1):
            yield MISSING, f"build profile {path.stem} without cheats", "ENABLE_DEBUG is set"


def check_firebase(root, app_id, platforms):
    projects = {}
    if "Android" in platforms:
        path = one(root, "Assets/**/google-services.json")
        try:
            data = json.loads(read(path)) if path else {}
        except ValueError:
            data = {}
        names = [c.get("client_info", {}).get("android_client_info", {}).get("package_name") for c in data.get("client", [])]
        projects["Android"] = data.get("project_info", {}).get("project_id")
        yield (OK if app_id in names else MISSING, "google-services.json for this app",
               f"project {projects['Android']}" if app_id in names else f"holds {names or 'nothing'}")
    if "iOS" in platforms:
        path = one(root, "Assets/**/GoogleService-Info.plist")
        try:
            data = plistlib.loads(path.read_bytes()) if path else {}
        except Exception:  # noqa: BLE001 — a broken file counts as missing
            data = {}
        projects["iOS"] = data.get("PROJECT_ID")
        good = data.get("BUNDLE_ID") == app_id
        yield (OK if good else MISSING, "GoogleService-Info.plist for this app",
               f"project {projects['iOS']}" if good else f"holds {data.get('BUNDLE_ID') or 'nothing'}")
    if len(projects) == 2 and None not in projects.values() and len(set(projects.values())) > 1:
        yield MISSING, "one Firebase project for both platforms", ", ".join(projects.values())


def check_ads(root, platforms):
    path = one(root, "Assets/**/AppLovinSettings.asset") or one(root, "Packages/**/AppLovinSettings.asset")
    if not path:
        return
    text = read(path)
    for platform in platforms:
        value = field(text, f"adMob{'Ios' if platform == 'iOS' else 'Android'}AppId")
        good = re.fullmatch(r"ca-app-pub-\d{16}~\d+", value) and TEST_ADMOB not in value
        yield (OK if good else MISSING, f"AdMob app ID, {platform}", value or "empty: an app with AdMob crashes at the start")
    try:
        flow = json.loads(read(root / "ProjectSettings/AppLovinInternalSettings.json") or "{}")
    except ValueError:
        flow = {}
    url = flow.get("consentFlowPrivacyPolicyUrl", "")
    good = flow.get("consentFlowEnabled") and url.startswith("https://")
    yield OK if good else WARN, "consent form with the store account's privacy page", url or "off or no link"


def check_iap(root, platforms):
    path = one(root, "Assets/**/IapConfig.asset")
    if not path or "Android" not in platforms:
        return
    key = "".join(field(read(path), "googlePlayLicenceKey").split())
    try:
        good = len(base64.b64decode(key, validate=True)) > 200
    except ValueError:
        good = False
    yield OK if good else MISSING, "Google Play licence key", "set" if good else "empty or cut off: receipts cannot be checked"


def check_play_quality(root, platforms):
    """Settings behind the Play Console's optimisation warnings. docs/ANDROID.md, Google Play quality."""
    if "Android" not in platforms:
        return
    settings = read(root / "ProjectSettings/ProjectSettings.asset")
    android = [p for p in sorted((root / "Assets").rglob("*.asset"))
               if "Build Profiles" in p.parts and p.stem.lower().startswith("android")]
    profiles = [p for p in android if "release" in p.stem.lower()] or android
    for path in profiles:
        text = read(path)
        own = re.search(r"AndroidMinifyRelease: (\d)", text) or re.search(r"AndroidMinifyRelease: (\d)", settings)
        on = bool(own) and own.group(1) == "1"
        yield OK if on else WARN, f"R8 in build profile {path.stem}", "on" if on else "off (Minify > Release)"
        level, form = field(text, "m_DebugSymbolLevel"), field(text, "m_DebugSymbolFormat")
        inside = level.isdigit() and int(level) >= 2 and form.isdigit() and int(form) & 2      # 2 = include in the app bundle
        yield OK if inside else WARN, f"symbols in the app bundle, {path.stem}", "on" if inside else "off: no function names in the Play Console"
    if not profiles:
        yield WARN, "Android build profile", "none found: R8 and symbols not checked"

    plugins = root / "Assets/Plugins/Android"
    launcher, main_gradle = read(plugins / "launcherTemplate.gradle"), read(plugins / "mainTemplate.gradle")
    density = re.search(r"density\s*\{[^}]*enableSplit\s*=?\s*true", launcher)
    yield OK if density else WARN, "density splits", "on" if density else "off: Unity's own launcherTemplate.gradle turns them off"
    if "mediation:vungle-adapter" in main_gradle:
        ignored = re.search(r"ignoreFrom[^\n]*vungle-adapter", launcher)
        yield OK if ignored else WARN, "R8 rules of the MAX Vungle adapter", \
            "ignored" if ignored else "one of them keeps all of com.google.android.gms.internal and can put R8 under Google's 25%"


def gh_names(kind, repo, environment=None):
    command = ["gh", kind, "list", "-R", repo, "--json", "name"] + (["-e", environment] if environment else [])
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip() or "gh failed")
    return {row["name"] for row in json.loads(done.stdout)}


def check_github(repo, environment, platforms, names=gh_names):
    secrets, own_secrets = names("secret", repo), names("secret", repo, environment)
    variables, own_variables = names("variable", repo), names("variable", repo, environment)
    for platform in platforms:
        for name in SECRETS[platform]:
            if name in own_secrets:
                yield OK, f"secret {name}", environment
            elif name in secrets:
                yield (WARN, f"secret {name}", "repository only: is it the key of this store account?") if name in STORE_BOUND \
                    else (OK, f"secret {name}", "repository")
            else:
                yield MISSING, f"secret {name}", "not set"
        for name in VARIABLES[platform]:
            level = OK if name in own_variables else WARN if name in variables else MISSING
            yield level, f"variable {name}", {OK: environment, WARN: "repository only", MISSING: "not set"}[level]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[1])
    parser.add_argument("--root", required=True, help="Unity project folder (holds Assets/)")
    parser.add_argument("--app-id", required=True, help="package name / bundle ID on the stores")
    parser.add_argument("--platforms", default="Android,iOS")
    parser.add_argument("--repo", default="", help="owner/name; also check GitHub secrets and variables")
    parser.add_argument("--environment", default="production", help="GitHub Environment with the store keys")
    parser.add_argument("--json", default="", help="write the result to this file")
    args = parser.parse_args(argv)
    root, platforms = Path(args.root), [p.strip() for p in args.platforms.split(",") if p.strip()]
    if not (root / "ProjectSettings/ProjectSettings.asset").is_file():
        parser.error(f"{root} is not a Unity project")
    if not platforms or set(platforms) - set(SECRETS):
        parser.error("--platforms takes Android, iOS or both")

    rows = [*check_identity(root, args.app_id, platforms), *check_firebase(root, args.app_id, platforms),
            *check_ads(root, platforms), *check_iap(root, platforms),
            *check_play_quality(root, platforms)]
    if args.repo:
        try:
            rows += check_github(args.repo, args.environment, platforms)
        except (OSError, RuntimeError) as exc:
            rows.append((WARN, "GitHub secrets and variables", f"not checked: {exc}"))

    for level, what, detail in rows:
        print(f"{MARK[level]}  {what}: {detail}")
    missing = sum(level == MISSING for level, *_ in rows)
    print(f"\n{missing} missing, {sum(level == WARN for level, *_ in rows)} to look at")
    if args.json:
        Path(args.json).write_text(json.dumps([dict(zip(("level", "what", "detail"), r)) for r in rows], indent=2), encoding="utf-8")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
