#!/usr/bin/env python3
"""
check_play_quality.py
Will Google Play show an optimisation warning for this app bundle?

Reads what the build tools already wrote into the AAB and compares it with what
the Play Console asks for:

    * R8: optimisation, obfuscation and shrinking, at least 25% each
    * native debug symbols inside the bundle, or native crashes and ANRs in the
      Play Console have no function names
    * density splits, or every phone downloads the pictures of all densities

It never fails the build: a gap is a `::warning::` and a line in the job summary.
Standard library only. An APK has none of this data, so it is skipped.

    check_play_quality.py --artifact build/Android/Game.aab

Exit 0 = checked or skipped, 2 = usage error. docs/ANDROID.md says how to fix a gap.
"""

import argparse
import json
import os
import re
import sys
import zipfile
from pathlib import Path

MIN_PERCENT = 25            # Play Console, "DEX code optimization"
GAME_DEX_LIMIT_MB = 50      # Google applies it to games with this much DEX code or more
R8_JSON = "BUNDLE-METADATA/com.android.tools/r8.json"
SYMBOLS = "BUNDLE-METADATA/com.android.tools.build.debugsymbols/"
SCREEN_DENSITY = 2          # SplitDimension.Value in bundletool's config.proto
FIX = "docs/ANDROID.md, Google Play quality"


def varint(data, i):
    value = shift = 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, i


def fields(data):
    """(field number, value) of one protobuf message; value is an int or bytes."""
    i = 0
    while i < len(data):
        key, i = varint(data, i)
        wire = key & 7
        if wire == 0:
            value, i = varint(data, i)
        else:
            size, i = varint(data, i) if wire == 2 else ({1: 8, 5: 4}[wire], i)
            value, i = data[i:i + size], i + size
        yield key >> 3, value


def splits_density(config):
    """BundleConfig.optimizations(2).splits_config(1).split_dimension(1) {value(1), negate(2)}"""
    for number, optimizations in fields(config):
        if number != 2:
            continue
        for number, splits in fields(optimizations):
            if number != 1:
                continue
            for number, dimension in fields(splits):
                if number == 1:
                    entry = dict(fields(dimension))
                    if entry.get(1) == SCREEN_DENSITY:
                        return not entry.get(2)
    return True             # bundletool splits by density unless the bundle says no


def check(path):
    """Rows of (good, what, detail)."""
    with zipfile.ZipFile(path) as bundle:
        names = bundle.namelist()
        dex = sum(i.file_size for i in bundle.infolist() if re.fullmatch(r"[^/]+/dex/[^/]+\.dex", i.filename)) / 1e6
        stats = json.loads(bundle.read(R8_JSON)).get("stats", {}) if R8_JSON in names else None
        native = any(re.fullmatch(r"[^/]+/lib/.+\.so", n) for n in names)
        symbols = any(n.startswith(SYMBOLS) for n in names)
        density = splits_density(bundle.read("BundleConfig.pb"))

    if stats is None:
        yield dex < GAME_DEX_LIMIT_MB, "R8", f"off, {dex:.0f} MB of DEX code (Google's limit for a game without R8 is {GAME_DEX_LIMIT_MB} MB)"
    else:
        for what, key in (("optimisation", "noOptimizationPercentage"), ("obfuscation", "noObfuscationPercentage"),
                          ("shrinking", "noShrinkingPercentage")):
            if key in stats:
                percent = 100 - stats[key]
                yield percent >= MIN_PERCENT, f"R8 {what}", f"{percent:.1f}% (Google asks for {MIN_PERCENT}%), {dex:.0f} MB of DEX code"
            else:
                yield False, f"R8 {what}", "no number in the bundle"
    if native:
        yield symbols, "native debug symbols", "in the bundle" if symbols else "not in the bundle: native crashes have no function names"
    yield density, "density splits", "on" if density else "off: every phone downloads all densities"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[1])
    parser.add_argument("--artifact", required=True, help="the .aab")
    path = Path(parser.parse_args(argv).artifact)
    if path.suffix.lower() != ".aab":
        print(f"{path.name} is not an app bundle: Google Play quality not checked")
        return 0
    try:
        rows = list(check(path))
    except (OSError, zipfile.BadZipFile, KeyError, ValueError, IndexError, TypeError) as exc:
        print(f"::warning::Google Play quality not checked: {type(exc).__name__}: {exc}")
        return 0

    for good, what, detail in rows:
        print(f"{'ok    ' if good else 'GAP   '}  {what}: {detail}")
        if not good:
            print(f"::warning title=Google Play quality::{what}: {detail}. How to fix: {FIX}")
    target = os.environ.get("GITHUB_STEP_SUMMARY")
    if target:
        with open(target, "a", encoding="utf-8") as summary:
            summary.write("### Google Play quality\n\n| Check | Status | Detail |\n|---|---|---|\n")
            summary.writelines(f"| {what} | {'✅' if good else '⚠️'} | {detail} |\n" for good, what, detail in rows)
            summary.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
