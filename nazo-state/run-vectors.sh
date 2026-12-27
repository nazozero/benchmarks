#!/usr/bin/env bash
# Python dependencies stay outside the frozen source tree.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
envdir="${XDG_CACHE_HOME:-$HOME/.cache}/resp-vector-v1"
if [[ ! -x "$envdir/bin/python" ]]; then
    python3 -m venv "$envdir"
fi
if ! "$envdir/bin/python" -c 'import numpy,h5py' 2>/dev/null; then
    "$envdir/bin/python" -m pip install 'numpy==2.2.6' 'h5py==3.13.0'
fi
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
exec "$envdir/bin/python" -B "$here/vector_run.py" run "$@"
