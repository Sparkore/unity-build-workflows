#!/usr/bin/env python3
"""Does this commit need a new data version, or is the newest published one the same? (content-plan.yml)

The app plays the data the hub serves, not its own copy: without this, a staging build plays whatever was served before.
Compares the files the data is made of with the commit the newest data version was built from ("gitSha" in its public
data-build.json). Writes to GITHUB_OUTPUT:
  release-id=d-...   something changed (or cannot be compared): the app build keeps its data under this id, to be published
  versions=...       the newest is the same: {"data-Android": "0.0.2.4", "data-iOS": "0.0.2.4"}, to be served as it is

Environment: CONTENT_TARGETS, CONTENT_PROJECT, PLATFORMS ("Android,iOS" or "Android + iOS"), UNITY_PROJECT (its folder; "." is
the current one), DATA_PATHS (optional: what the data is made of, one path per line, {version} = the active blueprint version).
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

# The proxy in front of the storage refuses Python's default client name.
USER_AGENT = "unity-build-workflows"
GAP = 10   # deleted versions leave holes in the numbers: the newest is the last one before this many are missing
SETTINGS = "Assets/Resources/GameConfigs/BlueprintConfig.asset"
CONTENT_SETTINGS = "Assets/Resources/GameConfigs/RemoteContentConfig.asset"
GROUPS = "Assets/AddressableAssetsData/AssetGroups"


def data_files(blueprint_version):
    """What the data bundle is made of, in the Unity project: DATA_PATHS, else where Core keeps it."""
    own = [line.strip().replace("{version}", blueprint_version) for line in os.environ.get("DATA_PATHS", "").splitlines() if line.strip()]
    return own or [f"Assets/BlueprintData/{blueprint_version}", SETTINGS, CONTENT_SETTINGS, f"{GROUPS}/Blueprint.asset",
            f"{GROUPS}/Schemas/Blueprint_BundledAssetGroupSchema.asset", "ProjectSettings/ProjectVersion.txt"]


def read_report(bases, project, platform, version, opener=urllib.request.urlopen):
    """data-build.json of a version from the first storage that has it; None when none has."""
    key = f"{project}/{platform}/data/{version}/data-build.json"
    problem = None
    for base in bases:
        url = base.replace("{path}", key) if "{path}" in base else f"{base.rstrip('/')}/{key}?t={int(time.time())}"
        try:
            with opener(urllib.request.Request(url, headers={"User-Agent": USER_AGENT}), timeout=20) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            if error.code != 404:
                problem = error
        except (OSError, ValueError) as error:
            problem = error
    if problem:
        raise RuntimeError(f"{key} cannot be read: {problem}")
    return None


def newest(read, blueprint_version):
    """(version, report) with the highest number, or (None, None). read(version) gives a report or None."""
    found, first = (None, None), 1
    with ThreadPoolExecutor(GAP) as pool:
        while True:
            versions = [f"{blueprint_version}.{number}" for number in range(first, first + GAP)]
            present = [(version, report) for version, report in zip(versions, pool.map(read, versions)) if report]
            if not present:
                return found
            found, first = present[-1], first + GAP


def is_same(project_folder, sha, files, run=subprocess.run):
    """True when the files are the same in this commit and in sha."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
        return False
    if run(["git", "fetch", "--quiet", "--depth=1", "--filter=blob:none", "origin", sha]).returncode:
        return False   # the commit is gone (a deleted branch): publish again
    return run(["git", "diff", "--quiet", sha, "HEAD", "--", *(f"{project_folder}/{file}" if project_folder != "." else file for file in files)]).returncode == 0


def plan(platforms, project_folder, blueprint_version, read, same=is_same):
    """(reason, versions): versions is None when a new one has to be published."""
    versions = {}
    for platform in platforms:
        version, report = newest(lambda number: read(platform, number), blueprint_version)
        if not version:
            return f"{platform} has no data {blueprint_version} yet", None
        if versions and version not in versions.values():
            return f"the platforms are on different versions ({platform}: {version})", None
        if not same(project_folder, report.get("gitSha"), data_files(blueprint_version)):
            return f"the data changed since {version}", None
        versions[f"data-{platform}"] = version
    return f"the data is the same as in {version}", versions


def main():
    folder = os.environ["UNITY_PROJECT"]
    bases = [target["public_base_url"] for target in json.loads(os.environ["CONTENT_TARGETS"]) if target.get("public_base_url")]
    platforms = [name.strip() for name in re.split(r"[+,]", os.environ["PLATFORMS"]) if name.strip()]
    blueprint_version = re.search(r"^\s*currentBlueprintVersion:\s*(\S+)", Path(folder, SETTINGS).read_text(encoding="utf-8"), re.M)[1]
    try:
        reason, versions = plan(platforms, folder, blueprint_version, lambda platform, version: read_report(bases, os.environ["CONTENT_PROJECT"], platform, version))
    except RuntimeError as error:
        reason, versions = str(error), None
    release_id = f"d-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}-{secrets.token_hex(3)}"
    text = f"Data: {reason}, " + ("served as it is." if versions else "a new version is published.")
    print(text)
    for name, line in (("GITHUB_STEP_SUMMARY", text), ("GITHUB_OUTPUT", f"versions={json.dumps(versions)}" if versions else f"release-id={release_id}")):
        if os.environ.get(name):
            with open(os.environ[name], "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
