#!/bin/sh
# Check 4 (docs/DESIGN.md#build-and-release): what of ours an image holds is exactly its app's
# and the shared parts the app declares, file by file, and nothing else -- no other app's code, no
# second copy, no package an index handed over in place of one of ours. No image holds Markdown
# but license notices, nor pip, nor its cache. Each holds our license, and what it says of others'
# work is true of it (docs/DESIGN.md#license-and-notices).
# Runs nothing on the host but docker, sh, grep, sort and diff.
#
# Usage: docker/check-image.sh <app> <image>     (from the repository's root)
set -eu

app=$1
image=$2
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

# The app's directory and its parts', as its pyproject.toml declares them ([tool.agentic]).
parts=$(sed -n 's/^parts = \[\(.*\)\]$/\1/p' "$app/pyproject.toml" | tr -d '",')
dirs=$app
for part in $parts; do dirs="$dirs shared/$part"; done
# The repository's side, in a container, the tree read-only.
docker run --rm -v "$PWD:/repo:ro" -w /repo --entrypoint sh python:3.13-slim-bookworm -c "
  { for dir in $dirs; do
      (cd \"\$dir/src/agentic_operator\" && find . -type f ! -path '*/__pycache__/*' -exec sha256sum {} +)
    done
    sha256sum LICENSE NOTICE THIRD_PARTY_NOTICES | sed 's|  |  /licenses/|'
  } | sort" >"$work/expected"
# The image's side, by its own sh and find, as root so no directory hides from it: every
# directory named agentic_operator, wherever it is.
docker run --rm --user 0 --entrypoint sh "$image" -c '
  { find / -xdev -type d -name agentic_operator 2>/dev/null | while read -r dir; do
      (cd "$dir" && find . -type f ! -path "*/__pycache__/*" -exec sha256sum {} +)
    done
    find /licenses -type f -exec sha256sum {} + 2>/dev/null
  } | sort
  find / -xdev -type f -iname "*.md" ! -path "*/licenses/*" ! -iname "*LICEN[CS]E*" \
    ! -iname "COPY*" ! -iname "*NOTICE*" ! -iname "AUTHORS*" 2>/dev/null | sed "s/^/markdown: /"
  find /root/.cache /home/*/.cache -type f 2>/dev/null | sed "s/^/cache: /"' >"$work/actual"
# What the notices say of others' work is true of this image, by its own Python.
docker run --rm --user 0 -v "$PWD/docker/check_notices.py:/check_notices.py:ro" \
  --entrypoint python "$image" -I /check_notices.py "$app" >>"$work/actual"
absent=pip
# What kube and providers bring and a runner does not take, transitively included: the API server
# client and the tracker drivers' library (docs/DESIGN.md#threat-model).
case $app in runner-*) absent="pip kubernetes gitlab" ;; esac
# shellcheck disable=SC2086
docker run --rm --entrypoint python "$image" -c '
import importlib.util, sys
for module in sys.argv[1:]:
    if importlib.util.find_spec(module):
        print("importable:", module)' $absent >>"$work/actual"

if ! diff -u "$work/expected" "$work/actual" >"$work/diff"; then
  echo "check 4: $image holds other than the $app app's own (- the repository, + the image):" >&2
  cat "$work/diff" >&2
  exit 1
fi
echo "check 4: $image holds the $app app's own, and nothing else"
