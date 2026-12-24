#!/usr/bin/env bash
# Strict eight-service campaign. This does not install or replace software.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
if [[ ${1:-} == --incremental ]]; then
    exec python3 -B "$here/auto.py" --preset nazo redis valkey kevy kividb dragonfly keydb garnet --scope full "$@"
fi
publish=()
if [[ ${1:-} == --publish ]]; then publish=(--publish); shift; fi
out=${1:-"$PWD/resp-$(date -u +%Y%m%dT%H%M%SZ)"}
if (( $# > 1 )); then echo "usage: bash run-eight.sh [--publish] [new-output-directory]" >&2; exit 2; fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else "Python 3.11+ required")'
openssl version | grep -q '^OpenSSL 3\.' || { echo "OpenSSL 3 required" >&2; exit 2; }
exec python3 -B "$here/auto.py" --preset nazo redis valkey kevy kividb dragonfly keydb garnet --scope full --run "$out" "${publish[@]}"
