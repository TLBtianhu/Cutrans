#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if [ "${CUTRANS_BUILD_GUARD:-}" != "$PWD" ]; then
  exec python3 -B tools/dev_space.py -- ./tools/setup.sh "$@"
fi
prefix=${CUTRANS_TASK_DIR:+${CUTRANS_TASK_DIR}/build}
for arg in "$@"; do
  case "$arg" in -p|--prefix|--prefix=*) prefix=;; esac
done
if [ -n "$prefix" ]; then set -- --prefix "$prefix" "$@"; fi
exec zig build "$@"
