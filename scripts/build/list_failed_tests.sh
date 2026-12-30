#!/usr/bin/env bash
# list_failed_tests.sh RESULTS_XML... -- the full name of every failed test in
# NUnit3 results files, one per line. Plain grep and sed: the test lanes may
# have no python3.
set -euo pipefail

for file in "$@"; do
  { grep -oE '<test-case [^>]*result="Failed"' "${file}" || true; } |
    sed -nE 's/^.* fullname="([^"]*)".*$/\1/p' |
    sed -e 's/&lt;/</g' -e 's/&gt;/>/g' -e 's/&quot;/"/g' -e "s/&apos;/'/g" -e 's/&amp;/\&/g'
done
