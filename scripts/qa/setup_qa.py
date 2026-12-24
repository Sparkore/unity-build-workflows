#!/usr/bin/env python3
"""Checks what a project needs for the QA job after its builds, and with --apply sets up what can be set up.

  python setup_qa.py                                     # in the project's checkout: what is there, what is missing, how to fix it
  python setup_qa.py --apply --devices 127.0.0.1:16448   # writes the missing files and the QA_DEVICES variable

Needs the GitHub CLI, logged in. Never reads or prints a secret's value, never replaces a file. Exit code 1 = something is missing.
Guide: docs/QA.md.
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

TOOLKIT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(TOOLKIT / "scripts/common"))
from discord_voice import Voice  # noqa: E402
SECRETS = {
    "SUBMODULE_SSH_KEY": "an SSH key that can read the Core repository",
    "FIREBASE_SERVICE_ACCOUNT_JSON": "a service account with the role Firebase App Distribution Admin",
    "DISCORD_WEBHOOK_URL": "a webhook of the build channel",
}


def gh(*command):
    """The JSON or text that gh prints, None when it fails (no access, not found)."""
    result = subprocess.run(["gh", *command], capture_output=True, text=True, encoding="utf-8")
    return result.stdout.strip() if result.returncode == 0 else None


class Report:
    def __init__(self):
        self.missing = 0

    def ok(self, text):
        print(f"  ok       {text}")

    def note(self, text):
        print(f"  note     {text}")

    def bad(self, text, fix):
        self.missing += 1
        print(f"  MISSING  {text}\n           -> {fix}")


def names(kind, repo):
    """Names of the repository's secrets or variables, those of the organization included."""
    found = set()
    for path in (f"repos/{repo}/actions/{kind}", f"repos/{repo}/actions/organization-{kind}"):
        text = gh("api", "--paginate", path, "--jq", f".{kind}[].name")
        found |= set((text or "").split())
    return found


def unity_project(root):
    """The folder of the Unity project in the checkout, '.' when it is the root. None when there is none."""
    for version in sorted([*root.glob("ProjectSettings/ProjectVersion.txt"), *root.glob("*/ProjectSettings/ProjectVersion.txt")]):
        return version.parent.parent.relative_to(root).as_posix()
    return None


def core_submodule(root, project):
    """The path of the submodule that is Core, from the Unity project's folder; None when there is none."""
    text = (root / ".gitmodules").read_text(encoding="utf-8") if (root / ".gitmodules").is_file() else ""
    for path in re.findall(r"^\s*path\s*=\s*(\S+)", text, re.M):
        if path.endswith("com.gdk.core"):
            return path if project == "." else path.removeprefix(project + "/")
    return None


def check_files(root, report, apply):
    project = unity_project(root)
    if project is None:
        report.bad("a Unity project in this folder", "start this in the project's checkout")
        return
    core = core_submodule(root, project)
    if core is None:
        report.bad("Core as a submodule (Packages/com.gdk.core)", "add it, see Core's README")
    elif not (root / project / core / "DebugModule/QA/Tools~/qa.py").is_file():
        report.bad("Core's DebugModule/QA", "git submodule update --init, or move the submodule to a Core that has the QA bot")
    else:
        report.ok(f"Core with the QA bot ({core})")

    plan = root / project / "qa.json"
    if not plan.is_file():
        report.bad(f"{plan.relative_to(root).as_posix()}: package and suites", "write the scenarios first, see Core DebugModule/README.md, 'QA bot'")
    else:
        try:
            data = json.loads(plan.read_text(encoding="utf-8"))
            missing = [suite for suite in ("smoke", "full") if not data.get("suites", {}).get(suite)]
            if missing or not data.get("package"):
                report.bad("qa.json: " + ", ".join(["package"] * (not data.get("package")) + [f"suite {suite}" for suite in missing]), "add it")
            else:
                report.ok(f"qa.json for {data['package']}")
        except ValueError as error:
            report.bad("a readable qa.json", str(error))

    workflows = root / ".github/workflows"
    text = "".join(path.read_text(encoding="utf-8") for path in workflows.glob("*.yml")) if workflows.is_dir() else ""
    if "qa-android.yml@" in text:
        report.ok("a workflow that calls qa-android.yml")
    elif (workflows / "13-qa.yml").exists():
        report.bad("a 13-qa.yml that calls qa-android.yml", "yours does not: compare it with templates/consumer-13-qa.yml")
    elif apply:
        workflows.mkdir(parents=True, exist_ok=True)
        template = (TOOLKIT / "templates/consumer-13-qa.yml").read_text(encoding="utf-8")
        (workflows / "13-qa.yml").write_text(template.replace("project-path: '.' ", f"project-path: '{project}' "), encoding="utf-8", newline="\n")
        report.ok("wrote .github/workflows/13-qa.yml")
        text += template
    else:
        report.bad(".github/workflows/13-qa.yml", "--apply writes it")
    if "13-qa.yml\n" in re.sub(r"[ \t]*(#.*)?$", "", text, flags=re.M) and "uses: ./.github/workflows/13-qa.yml" in text:
        report.ok("the build workflow starts it")
    else:
        report.bad("the job `qa` in the build workflow", "copy the `qa` input and job from templates/consumer-10-build-development.yml")

    discord = root / ".github/discord.json"
    data = {}
    if discord.is_file():
        try:
            data = json.loads(discord.read_text(encoding="utf-8"))
        except ValueError as error:
            report.bad("a readable .github/discord.json", str(error))
    voice = Voice(data)
    if voice.who(voice.owners):
        report.ok(f"people to call: {len(voice.who(voice.owners))} in .github/discord.json")
    else:
        report.note("nobody is called when a test fails: put Discord IDs under people, and owners, in .github/discord.json (templates/discord.example.json)")


def check_github(repo, report, apply, devices):
    secrets, variables = names("secrets", repo), names("variables", repo)
    for name, what in SECRETS.items():
        if name in secrets:
            report.ok(f"secret {name}")
        else:
            report.bad(f"secret {name}: {what}", f"gh secret set {name} -R {repo}   (or once for the organization: --org <org> --visibility all)")
    if "DISCORD_BOT_TOKEN" in secrets:
        report.ok("secret DISCORD_BOT_TOKEN")
    else:
        report.note("no secret DISCORD_BOT_TOKEN: fine when the build channel is a forum; in a text channel every build shares one thread")
    if "QA_DRIVE_FOLDER" in variables:
        report.ok("variable QA_DRIVE_FOLDER")
    else:
        report.note(f"no variable QA_DRIVE_FOLDER: the results are not kept in Google Drive (docs/QA.md). Keep them: gh variable set QA_DRIVE_FOLDER -R {repo} -b <folder link>")
    if "DISCORD_QA_CHANNEL" in variables:
        report.ok("variable DISCORD_QA_CHANNEL")
    else:
        report.note(f"no variable DISCORD_QA_CHANNEL: the threads go to the build channel. Another channel: gh variable set DISCORD_QA_CHANNEL -R {repo} -b <channel ID>")
    if "FIREBASE_APP_ID_ANDROID" in variables:
        report.ok("variable FIREBASE_APP_ID_ANDROID")
    else:
        report.bad("variable FIREBASE_APP_ID_ANDROID", f"gh variable set FIREBASE_APP_ID_ANDROID -R {repo} -b 1:...:android:...")
    if devices and apply:
        if gh("variable", "set", "QA_DEVICES", "-R", repo, "-b", devices) is None:
            report.bad("variable QA_DEVICES", "gh could not set it: you need write access")
        else:
            report.ok(f"set QA_DEVICES to {devices}")
    elif "QA_DEVICES" in variables:
        report.ok("variable QA_DEVICES")
    else:
        report.bad("variable QA_DEVICES (QA is off without it)", "--apply --devices <serials>; scripts/qa/setup_emulators.ps1 prints those of the emulators")

    # An organization's runners are only listed for its admins.
    found = [json.loads(line) for path in (f"repos/{repo}/actions/runners", f"orgs/{repo.split('/')[0]}/actions/runners")
             for line in (gh("api", path, "--jq", ".runners[] | {name, status, labels: [.labels[].name]} | tojson") or "").splitlines()]
    windows = [runner for runner in found if "Windows" in runner["labels"]]
    if any(runner["status"] == "online" for runner in windows):
        report.ok("a Windows runner is online: " + ", ".join(runner["name"] for runner in windows))
    elif found:
        report.bad("an online Windows runner", "start the runner of the PC with the devices, or set the variable QA_RUNNER to its labels")
    else:
        report.note("cannot see any runner (listing them needs admin rights)")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", help="owner/name (default: the checkout's)")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="the project's checkout")
    parser.add_argument("--devices", default="", help="adb serials of the QA devices, separated by commas")
    parser.add_argument("--apply", action="store_true", help="write the missing workflow file, and QA_DEVICES when --devices is given")
    args = parser.parse_args()
    if not shutil.which("gh") or gh("auth", "status") is None:
        print("GitHub CLI missing or not logged in: gh auth login")
        return 1
    report, root = Report(), args.root.resolve()
    print("Files")
    check_files(root, report, args.apply)
    repo = args.repo or subprocess.run(["gh", "repo", "view", "--json", "nameWithOwner", "--jq", ".nameWithOwner"], capture_output=True, text=True, cwd=root).stdout.strip()
    print(f"GitHub {repo}")
    if repo:
        check_github(repo, report, args.apply, args.devices.strip())
    else:
        report.bad("a GitHub repository", "use --repo owner/name")
    print(f"\n{report.missing} missing" if report.missing else "\nReady: start a development build, or 'QA / Android' by hand")
    return 1 if report.missing else 0


if __name__ == "__main__":
    sys.exit(main())
