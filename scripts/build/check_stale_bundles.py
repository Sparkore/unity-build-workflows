#!/usr/bin/env python3
"""
check_stale_bundles.py
Does the app carry Addressables bundles of earlier builds?

Unity keeps the generated Gradle project in Library/Bee between builds. A bundle's
name carries its content hash, so every content change adds new files; when Bee's
record no longer matches (a Library that was moved, copied or restored) the old
ones stay and are packed again in every build. Nothing loads them.

Every .bundle inside the app must exist where the player build took it from:

    rc/  (embedded remote content)   <project>/Assets/StreamingAssets/rc
    aa/  (the player's own groups)   <project>/Library/com.unity.addressables/aa/<platform>

    check_stale_bundles.py --artifact build/Android/Game.apk --project-path MyGame

A folder whose source is missing is not checked. Reads .apk, .aab and .ipa.
Exit 0 = clean or nothing to check, 1 = stale bundles, 2 = usage error.
How to fix: docs/REMOTE_CONTENT.md, Bundles of earlier builds.
"""

import argparse
import os
import re
import sys
import zipfile
from pathlib import Path

# apk: assets/..., aab: base/assets/... (or an asset pack), ipa: Payload/X.app/Data/Raw/...
PACKED = re.compile(r"(?:(?:[^/]+/)?assets|Payload/[^/]+\.app/Data/Raw)/((?:rc|aa)/.+\.bundle)")


def packed_bundles(artifact):
    """{path below StreamingAssets: compressed size} of the bundles in the app."""
    with zipfile.ZipFile(artifact) as app:
        matches = ((PACKED.fullmatch(i.filename), i.compress_size) for i in app.infolist())
        return {m.group(1): size for m, size in matches if m}


def source_bundles(project):
    """Bundles this build should pack, per folder; None = no source on this machine."""
    embedded = project / "Assets/StreamingAssets/rc"
    own = project / "Library/com.unity.addressables/aa"
    return {
        "rc": {"rc/" + p.relative_to(embedded).as_posix() for p in embedded.rglob("*.bundle")} if embedded.is_dir() else None,
        # Addressables writes aa/<platform>/<...>; the player gets it as aa/<...>.
        "aa": {"aa/" + "/".join(p.relative_to(own).parts[1:]) for p in own.rglob("*.bundle")} if own.is_dir() else None,
    }


def stale(artifact, project):
    """(stale [(path, size)] largest first, number of bundles checked)."""
    source = source_bundles(project)
    checked = {p: s for p, s in packed_bundles(artifact).items() if source[p[:2]] is not None}
    found = [(p, s) for p, s in checked.items() if p not in source[p[:2]]]
    return sorted(found, key=lambda x: -x[1]), len(checked)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[1])
    parser.add_argument("--artifact", required=True, help="the .apk, .aab or .ipa")
    parser.add_argument("--project-path", required=True, help="the Unity project that built it")
    args = parser.parse_args(argv)
    try:
        found, checked = stale(args.artifact, Path(args.project_path))
    except (OSError, zipfile.BadZipFile) as exc:
        print(f"::warning::Bundles of earlier builds not checked: {type(exc).__name__}: {exc}")
        return 0

    if not found:
        print(f"{checked} bundle(s) in the app, none of an earlier build")
        return 0

    total = f"{len(found)} of {checked} bundles, {sum(s for _, s in found) / 1e6:.1f} MB"
    for path, size in found:
        print(f"{size / 1e6:8.1f} MB  {path}")
    print(f"::error title=Bundles of earlier builds::The app carries {total}, that this build did not make and nothing loads. "
          "How to fix: docs/REMOTE_CONTENT.md, Bundles of earlier builds")
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as summary:
            summary.write(f"### Bundles of earlier builds\n\n❌ {total}\n\n| Size | Bundle |\n|---:|---|\n")
            summary.writelines(f"| {size / 1e6:.1f} MB | `{path}` |\n" for path, size in found)
            summary.write("\n")
    return 1


if __name__ == "__main__":
    sys.exit(main())
