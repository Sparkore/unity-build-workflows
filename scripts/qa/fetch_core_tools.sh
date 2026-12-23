#!/usr/bin/env bash
# fetch_core_tools.sh -- the QA bot's runner (DebugModule/QA/Tools~) from the project's Core submodule, at the commit the project uses.
#
#   bash fetch_core_tools.sh <project checkout> <path of the submodule in it> <target folder>
#
# Only this folder is downloaded. SSH credentials: SUBMODULE_SSH_KEY and the other ways of scripts/common/fetch_submodules_ssh.sh.
set -Eeuo pipefail
game="$1" path="$2" target="$3"

if [[ -z "${QA_CORE_SSH_READY:-}" ]]; then
  export QA_CORE_SSH_READY=1
  exec bash "$(dirname "${BASH_SOURCE[0]}")/../common/fetch_submodules_ssh.sh" bash "${BASH_SOURCE[0]}" "$@"
fi

sha="$(git -C "$game" ls-tree HEAD "$path" | awk '$2 == "commit" {print $3}')"
name="$(git config -f "$game/.gitmodules" --get-regexp '^submodule\..*\.path$' | tr -d '\r' | awk -v path="$path" '$2 == path {print $1}')"
if [[ -z "$sha" || -z "$name" ]]; then
  echo "::error::$path is not a submodule of this repository (input core-path)"
  exit 1
fi
url="$(git config -f "$game/.gitmodules" "${name%.path}.url" | tr -d '\r')"

rm -rf "$target"
git init -q "$target"
git -C "$target" remote add origin "$url"
git -C "$target" sparse-checkout set --no-cone 'DebugModule/QA/Tools~'
git -C "$target" fetch -q --depth 1 --filter=blob:none origin "$sha"
git -C "$target" -c advice.detachedHead=false checkout -q FETCH_HEAD
if [[ ! -f "$target/DebugModule/QA/Tools~/qa.py" ]]; then
  echo "::error::Core at ${sha:0:8} has no QA bot: move the submodule to a newer Core"
  exit 1
fi
echo "Core ${sha:0:8} from $url"
