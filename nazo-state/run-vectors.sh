#!/usr/bin/env bash
# Python dependencies stay outside the frozen source tree.
set -euo pipefail
here=$(cd -- "$(dirname -- "$0")" && pwd)
envdir="${XDG_CACHE_HOME:-$HOME/.cache}/resp-vector-v1"
export PATH="$HOME/.cargo/bin:$PATH"
case " $* " in
  *" --offline "*) export PIP_NO_INDEX=1 ;;
  *" --services "*|*" --services="*|*" --help "*|*" -h "*) ;;
  *) . "$here/bootstrap-linux.sh" ;;
esac
if [[ ! -x "$envdir/bin/python" ]]; then
    python3 -m venv "$envdir"
fi
if ! "$envdir/bin/python" -c 'import numpy,h5py' 2>/dev/null; then
    "$envdir/bin/python" -m pip install 'numpy==2.2.6' 'h5py==3.13.0'
fi
if ! rustc --version >/dev/null 2>&1; then
    if [[ " $* " == *" --offline "* ]]; then
        echo "Offline vector ingestion requires an installed Rust compiler" >&2
        exit 1
    fi
    if ! command -v rustup >/dev/null; then
        curl -fsSL https://sh.rustup.rs | sh -s -- -y --default-toolchain none
    fi
    rustup toolchain install 1.100.0 --profile minimal
    export RESP_VECTOR_RUSTC="$(rustup which --toolchain 1.100.0 rustc)"
fi
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
driver=vector_run.py
if [[ "${1:-}" == "--high-recall" ]]; then
    shift
    driver=vector_high.py
fi
exec "$envdir/bin/python" -B "$here/$driver" run "$@"
