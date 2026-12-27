#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
. ./bootstrap-linux.sh
# The Debian 12 system CLI predates hybrid TLS groups. Keep its libraries intact.
if ! openssl list -tls-groups 2>/dev/null | grep -qi X25519MLKEM768; then
  tools="${XDG_CACHE_HOME:-$HOME/.cache}/resp-openssl-3.5.10"
  if [[ ! -x "$tools/apps/openssl" ]]; then
    git clone --depth 1 --branch openssl-3.5.10 https://github.com/openssl/openssl.git "$tools"
    (cd "$tools" && ./Configure --prefix="$tools/local" no-shared no-tests && make -j"$(nproc | awk '{print ($1>16?16:$1)}')" build_sw)
  fi
  export PATH="$tools/apps:$PATH" OPENSSL_CONF=/etc/ssl/openssl.cnf
fi
exec python -B linux_suite.py "$@"
