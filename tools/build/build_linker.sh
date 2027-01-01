#!/bin/sh
# Build the in-process Darwin linker used by the compiler component. Developer only.
set -eu
cd "$(dirname "$0")/../.."
root="${CUTRANS_LLVM_ROOT:-$PWD/vendor/native/llvm22}"
out="$PWD/vendor/native/link26"
version=22.1.8
sha=922f1817a0df7b1489272d18134ee0087a8b068828f87ac63b9861b1a9965888
archive="llvm-project-$version.src.tar.xz"
test "$(uname -m)" = arm64
test -f "$root/lib/libLLVMObject.a" || { echo 'Please run tools/build/compiler-sdk.sh first' >&2; exit 1; }
patcher="$PWD/tools/build/link26-min.py"
key=$(cat "$0" "$patcher" "$root/include/llvm/Config/llvm-config.h" | shasum -a 256 | cut -c1-64)
if test -s "$out/include/lld/Common/Driver.h" && test -s "$out/LICENSE.TXT" &&
   test -s "$out/liblldMachO26.a" && test "$(cat "$out/key")" = "$key"; then
  exit 0
fi
work=$(mktemp -d "${CUTRANS_SCRATCH_DIR:-${TMPDIR:-/tmp}}/lld26.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
if test -s "$out/$archive"; then
  src="$out/$archive"
else
  src="$work/$archive"
  curl --retry 2 -fsSL --connect-timeout 15 --max-time 600 "https://github.com/llvm/llvm-project/releases/download/llvmorg-$version/$archive" -o "$src"
fi
echo "$sha  $src" | shasum -a 256 -c -
cd "$work"
dir="llvm-project-$version.src/lld"
tar -xJf "$src" --strip-components=1 "$dir/MachO" "$dir/Common" "$dir/include" "$dir/LICENSE.TXT"
cd lld
python3 -B "$patcher"
sed "s/@LLD_VERSION@/$version/g" include/lld/Common/Version.inc.in > include/lld/Common/Version.inc
: > Common/VCSVersion.inc
DYLD_LIBRARY_PATH="${CUTRANS_ZSTD_LIBDIR:-/opt/homebrew/opt/zstd/lib}" "$root/bin/llvm-tblgen" -I "$root/include" -gen-opt-parser-defs MachO/Options.td -o MachO/Options.inc
export root
printf '%s\n' Common/*.cpp MachO/*.cpp MachO/Arch/*.cpp | xargs -n 1 -P 5 sh -c '
  exec xcrun clang++ -c -std=c++20 -Oz -Wno-deprecated-enum-enum-conversion -Wno-deprecated-anon-enum-enum-conversion -fno-exceptions -fno-rtti -DNDEBUG \
    -fvisibility=hidden -fvisibility-inlines-hidden -Iinclude -IMachO -isystem "$root/include" \
    "$1" -o "$1.o"
' compile
xcrun libtool -static -o liblldMachO26.a Common/*.o MachO/*.o MachO/Arch/*.o
mkdir -p "$out"
cp -R include "$out"/
cp LICENSE.TXT liblldMachO26.a "$out"/
echo "$key" > "$out/key"
