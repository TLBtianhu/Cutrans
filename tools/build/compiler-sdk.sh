#!/bin/sh
# Prepare the LLVM component for Apple Silicon builds. No changes to Homebrew.
set -eu
cd "$(dirname "$0")/../.."
root="${CUTRANS_LLVM_ROOT:-$PWD/vendor/native/llvm22}"
if [ -f "$root/include/llvm/Config/llvm-config.h" ]; then
  grep -q 'LLVM_VERSION_STRING "22.1.8"' "$root/include/llvm/Config/llvm-config.h"
  test -s "$root/lib/libLLVMOrcJIT.a"
  exit 0
fi
test ! -e "$root" || { echo "Incomplete LLVM source: $root" >&2; exit 1; }
test "$(uname -m)" = arm64
mkdir -p "$(dirname "$root")"
stage=$(mktemp -d "$(dirname "$root")/llvm.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
sha=32e35983ae6beb784c946e102f65cd2d361769469643c526409b7d63030a53ee
curl --retry 2 -fsSL --connect-timeout 15 --max-time 600 -H 'Authorization: Bearer QQ==' "https://ghcr.io/v2/homebrew/core/llvm/22/blobs/sha256:$sha" -o "$stage/llvm.tgz"
echo "$sha  $stage/llvm.tgz" | shasum -a 256 -c -
mkdir "$stage/sdk"
tar -xzf "$stage/llvm.tgz" --strip-components=2 -C "$stage/sdk"
test -s "$stage/sdk/lib/libLLVMOrcJIT.a"
mv "$stage/sdk" "$root"
