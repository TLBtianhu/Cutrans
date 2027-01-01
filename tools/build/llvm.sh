#!/bin/sh
# Host build only. Everything needed for compiling and loading plugin IR runs in-process.
set -eu
tree=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
root="${CUTRANS_LLVM_ROOT:-$tree/vendor/native/llvm22}"
zstd="${CUTRANS_ZSTD_ARCHIVE:-/opt/homebrew/opt/zstd/lib/libzstd.a}"
src="$tree/src/llvm"
test -s "$root/lib/libLLVMOrcJIT.a" || { echo '请先运行 tools/build/compiler-sdk.sh' >&2; exit 1; }
test -s "$zstd" || { echo '请通过 CUTRANS_ZSTD_ARCHIVE 指定静态 libzstd.a' >&2; exit 1; }
out=${1:?output path to the native component}
sh "$tree/tools/build/build_linker.sh"
lld="$tree/vendor/native/link26"
fingerprint=$(cat "$tree/tools/build/link.cpp" "$lld/key" "$src/Backend.h" "$src/Target.h" "$src/Portable.h" "$src/Backend.cpp" "$0" "$root/include/llvm/Config/llvm-config.h" | shasum -a 256 | cut -c1-64)
mkdir -p "$(dirname "$out")"
xcrun clang++ "-DCT_COMPILER_DIGEST=\"$fingerprint\"" \
  -std=c++20 -arch arm64 -Os -fno-exceptions -fno-rtti -fvisibility-inlines-hidden \
  -DNDEBUG -isystem "$root/include" "$src/Backend.cpp" -dynamiclib \
  -Wl,-install_name,@rpath/libcutrans-llvm.dylib -Wl,-dead_strip,-x,-S \
  -Wl,-exported_symbol,_ct30_version -Wl,-exported_symbol,_ct30_inspect -Wl,-exported_symbol,_ct30_compile \
  -Wl,-exported_symbol,_ct30_dylib -I"$src" -I"$lld/include" "$tree/tools/build/link.cpp" "$lld/liblldMachO26.a" \
  "$root"/lib/libLLVM*.a "$zstd" -lz -lncurses -lxml2 -ledit -liconv \
  -framework CoreFoundation -framework Security -o "$out"
