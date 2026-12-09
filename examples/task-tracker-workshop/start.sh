#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 || ! -d "$1" ]]; then
  printf 'Укажите пустую папку для учебного репозитория, например созданную через mktemp -d.\n' >&2
  exit 2
fi

example=$(cd -- "$(dirname -- "$0")" && pwd -P)
source_repo=$(git -C "$example" rev-parse --show-toplevel)
destination=$(cd -- "$1" && pwd -P)
if [[ "$destination/" == "$source_repo/"* || -n "$(ls -A -- "$destination")" ]]; then
  printf 'Выберите пустую папку вне рабочей копии Engineering Harness.\n' >&2
  exit 2
fi

repo="$destination/repo"
run="$destination/run"
mkdir -- "$repo" "$run"
cp -R -- "$example/starter/." "$repo/"

git -C "$repo" init --quiet --initial-branch=main --object-format=sha1
git -C "$repo" add -- .gitignore AGENTS.md CLAUDE.md REQUIREMENTS.md tests tools
git -C "$repo" -c user.name='Workshop Bootstrap' -c user.email='workshop@example.invalid' \
  -c commit.gpgsign=false commit --quiet -m 'Set up the task tracker workshop'
"$repo/tools/harness" install "$run" "$source_repo"
printf 'Учебный репозиторий: %s\nАртефакты прогона: %s\n' "$repo" "$run"
