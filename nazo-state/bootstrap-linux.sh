#!/usr/bin/env bash
set -euo pipefail
if [[ "$EUID" == 0 ]] && command -v apt-get >/dev/null; then
  apt-get update
  DEBIAN_FRONTEND=noninteractive apt-get install -y build-essential git openssl ca-certificates curl python3 python3-venv libssl-dev libcurl4-openssl-dev libunwind-dev libuuid1 uuid-dev pkg-config libicu-dev cmake clang lld skopeo patchelf
fi
export PATH="$HOME/.cargo/bin:$PATH"
if ! command -v rustup >/dev/null; then
  curl -fsSL https://sh.rustup.rs | sh -s -- -y --default-toolchain none
fi
envdir="${XDG_CACHE_HOME:-$HOME/.cache}/resp-vector-v1"
python3 -m venv "$envdir"
export PATH="$envdir/bin:$PATH"
python -m pip install uv
