#!/bin/sh
# Native speech for macOS: recognition on MLX, speaking on Accelerate. Copies
# the libraries both need next to them.
# Usage: tools/plugins/speech.sh OUTPUT_DIRECTORY [PUBLIC_SDK]
set -eu
tree=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
mlx="$tree/vendor/native/mlx"
sdk=$(CDPATH='' cd -- "${2:-$tree/sdk}" && pwd)
out=${1:?output directory}
test -s "$mlx/lib/libmlx.dylib" || { echo "缺少 $mlx" >&2; exit 1; }
test ! -e "$out" || { echo "拒绝覆盖 $out" >&2; exit 1; }
mkdir -p "$out"
out=$(CDPATH='' cd -- "$out" && pwd)
xcrun clang++ -std=c++20 -O3 -dynamiclib -arch arm64 -I"$mlx/include" -L"$mlx/lib" -lmlx \
  -Wl,-rpath,@loader_path -Wl,-install_name,@rpath/libcutrans-speech.dylib \
  "$tree/plugins/native/ct.speech/qwen.cpp" -o "$out/libcutrans-speech.dylib"
cd "$tree"
zig translate-c -target aarch64-macos -lc "$sdk/api/Timeline.h" > "$out/bindings.zig"
zig build-lib -dynamic -O ReleaseFast -fstrip --dep ort --dep cutrans \
  -Mroot=plugins/native/ct.speech/voice/api.zig -Mort=vendor/native/ort/ort.zig \
  --dep cutrans_abi -Mcutrans="$sdk/api/Cutrans.zig" -Mcutrans_abi="$out/bindings.zig" \
  vendor/native/jtalk/libctjtalk.a -lc -lc++ -framework Accelerate -framework CoreFoundation \
  -install_name @rpath/libcutrans-voice.dylib -femit-bin="$out/libcutrans-voice.dylib"
rm -f "$out/bindings.zig" "$out/libcutrans-voice.dylib.o" "$out/api.o"
cp -c vendor/native/ort/lib/libonnxruntime.1.32.0.dylib "$out/libonnxruntime.dylib"
cp vendor/native/ort/LICENSE "$out/ONNX-LICENSE.txt"
cp vendor/native/ort/ThirdPartyNotices.txt "$out/ONNX-ThirdPartyNotices.txt"
cp plugins/native/ct.speech/voice/text/frontend/COPYING "$out/OpenJTalk-COPYING.txt"
for name in libmlx.dylib libjaccl.dylib mlx.metallib; do cp -c "$mlx/lib/$name" "$out/$name"; done
cp "$mlx/LICENSE" "$out/MLX-LICENSE.txt"
for name in "$tree"/plugins/native/ct.speech/LICENSE-*; do cp "$name" "$out/$(basename "$name").txt"; done
# The prebuilt reading library quotes its source paths in messages. Blank the
# home folder out. The length stays, so nothing moves.
for name in libcutrans-speech.dylib libcutrans-voice.dylib; do
  HOME_PATH="$HOME" perl -0777 -pi -e 'my $h=quotemeta $ENV{HOME_PATH}; my $x="/build".("_" x (length($ENV{HOME_PATH})-6)); s/$h/$x/g' "$out/$name"
  ! grep -q "$HOME" "$out/$name" || { echo "$name 里还有本机路径" >&2; exit 1; }
done
codesign --force --sign - "$out/libcutrans-speech.dylib" "$out/libcutrans-voice.dylib"
# What it was built from, next to what came out.
{ find plugins/native/ct.speech vendor/native/ort/ort.zig tools/plugins/speech.sh -type f ! -name .DS_Store -print0 | sort -z | xargs -0 shasum -a 256
  (cd "$sdk" && find api -type f ! -name .DS_Store -print0 | sort -z | xargs -0 shasum -a 256) | sed "s|  api/|  sdk/api/|"
  (cd "$out" && find . -type f -print0 | sort -z | xargs -0 shasum -a 256); } > "$out/../speech.tmp"
mv "$out/../speech.tmp" "$out/SHA256SUMS.txt"
