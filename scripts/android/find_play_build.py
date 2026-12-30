#!/usr/bin/env python3
"""
find_play_build.py
Prove that a versionCode is already on Google Play and say which track holds it.

Release / Android with `binary-source: google-play` promotes a build that
Build / Release uploaded itself, so there is no GitHub artifact to check. The
build's identity is what Google Play says it is. Fails closed: when the code is
on no testing track, or Play cannot be read, nothing may be promoted.

The track that is furthest along wins (alpha, beta, internal): that is the one a
production promotion starts from.

Read-only: the edit is always deleted, never committed.
Exit 0 = found, 1 = not found or not readable, 2 = usage error.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from check_build_number import load_credentials, summarise  # noqa: E402

SOURCES = ("alpha", "beta", "internal")
TRACKS = SOURCES + ("production",)


def read_tracks(service, package_name):
    """{track: [release, ...]} for the tracks that exist."""
    edit_id = service.edits().insert(packageName=package_name).execute()["id"]
    found = {}
    try:
        for track in TRACKS:
            try:
                info = service.edits().tracks().get(
                    packageName=package_name, editId=edit_id, track=track
                ).execute()
            except Exception as exc:  # noqa: BLE001 — a missing track is normal
                if "404" in str(exc) or "not found" in str(exc).lower():
                    continue
                raise
            found[track] = info.get("releases") or []
    finally:
        try:
            service.edits().delete(packageName=package_name, editId=edit_id).execute()
        except Exception:  # noqa: BLE001 — cleanup must not mask the real result
            pass
    return found


def holds(releases, code):
    return next((r for r in releases if str(code) in [str(c) for c in r.get("versionCodes") or []]), None)


def find(tracks, code):
    """(track, release) to promote from, or (None, None)."""
    for track in SOURCES:
        release = holds(tracks.get(track, []), code)
        if release:
            return track, release
    return None, None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Find a versionCode on Google Play's testing tracks")
    parser.add_argument("--package-name", required=True)
    parser.add_argument("--build-number", required=True, help="versionCode, e.g. 11")
    parser.add_argument("--build-version", default="", help="expected version name; a mismatch is a warning")
    args = parser.parse_args(argv)

    package, code = args.package_name.strip(), args.build_number.strip()
    if not package:
        print("::error::no package name: set the input package-name or the variable ANDROID_PACKAGE_NAME", file=sys.stderr)
        return 2
    if not code.isdigit() or int(code) <= 0:
        print(f"::error::build-number must be the versionCode of a build on Google Play, got '{code}'", file=sys.stderr)
        return 2
    raw = os.environ.get("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        print("::error::GOOGLE_PLAY_SERVICE_ACCOUNT_JSON is not set", file=sys.stderr)
        return 1

    try:
        from googleapiclient.discovery import build as google_build  # type: ignore

        service = google_build("androidpublisher", "v3", credentials=load_credentials(raw), cache_discovery=False)
        tracks = read_tracks(service, package)
    except Exception as exc:  # noqa: BLE001 — any failure means "unknown"
        print(f"::error::could not read the tracks of {package} on Google Play: {exc}", file=sys.stderr)
        return 1

    seen = {t: [c for r in rs for c in r.get("versionCodes") or []] for t, rs in tracks.items()}
    track, release = find(tracks, code)
    if track is None:
        print(f"::error::versionCode {code} of {package} is on no testing track. On Google Play: {seen}", file=sys.stderr)
        return 1

    name = str(release.get("name") or "")
    if args.build_version and args.build_version not in name:
        print(f"::warning::the release holding versionCode {code} is named '{name}', not '{args.build_version}'")
    live = holds(tracks.get("production", []), code) is not None
    print(f"[find_play_build] {package} versionCode {code} ('{name}', {release.get('status')}) is on '{track}'"
          f"{' and already on production' if live else ''}. All tracks: {seen}")
    summarise(["### Build on Google Play", "", f"- **Package:** {package}", f"- **Build:** {name} ({code})",
               f"- **Track:** {track}{', already on production' if live else ''}"])
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.write(f"track={track}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
