#!/bin/sh
# Separate attachments for the shared MLX runtime and the speech engines.
# Usage: tools/plugins/speech.sh NEW_ASSET_DIRECTORY [PUBLIC_SDK]
set -eu
tree=$(CDPATH='' cd -- "$(dirname -- "$0")/../.." && pwd)
mlx="$tree/vendor/native/mlx"
sdk=$(CDPATH='' cd -- "${2:-$tree/sdk}" && pwd)
dest=${1:?output directory}
test -s "$mlx/lib/libmlx.dylib" || { echo "缺少 $mlx" >&2; exit 1; }
test ! -e "$dest" || { echo "拒绝覆盖 $dest" >&2; exit 1; }
mkdir -p "$dest/ct.mlx" "$dest/ct.speech.asr" "$dest/ct.speech.gsv5"
dest=$(CDPATH='' cd -- "$dest" && pwd)
pool="$dest/ct.mlx"
asr="$dest/ct.speech.asr"
out="$dest/ct.speech.gsv5"
cd "$tree"
xcrun clang++ -std=c++20 -O3 -dynamiclib -arch arm64 -I"$mlx/include" -L"$mlx/lib" -lmlx \
  -Wl,-rpath,@loader_path -Wl,-install_name,@rpath/libcutrans-mlx.dylib \
  plugins/native/ct.mlx/pool.cpp -o "$pool/libcutrans-mlx.dylib"
for name in libmlx.dylib libjaccl.dylib mlx.metallib; do cp -c "$mlx/lib/$name" "$pool/$name"; done
cp "$mlx/LICENSE" "$pool/MLX-LICENSE.txt"
# ct.mlx loads both of these images before the consuming model opens.
xcrun clang++ -std=c++20 -O3 -dynamiclib -arch arm64 -I"$mlx/include" -Iplugins/native/ct.mlx \
  -L"$pool" -lcutrans-mlx -lmlx -Wl,-install_name,@rpath/libcutrans-speech.dylib \
  plugins/native/ct.speech/qwen.cpp -o "$asr/libcutrans-speech.dylib"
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
for name in "$pool/libcutrans-mlx.dylib" "$asr/libcutrans-speech.dylib" "$out/libcutrans-voice.dylib"; do
  HOME_PATH="$HOME" perl -0777 -pi -e 'my $h=quotemeta $ENV{HOME_PATH}; my $x="/build".("_" x (length($ENV{HOME_PATH})-6)); s/$h/$x/g' "$name"
  ! grep -q "$HOME" "$name" || { echo "$name 里还有本机路径" >&2; exit 1; }
  codesign --force --sign - "$name"
done
for pkg in ct.mlx ct.speech.asr ct.speech.gsv5; do
  dir="$dest/$pkg"
  case "$pkg" in
    ct.mlx) set -- plugins/native/ct.mlx ;;
    ct.speech.asr) set -- plugins/native/ct.speech/qwen.cpp plugins/native/ct.mlx/pool.h plugins/native/ct.speech/LICENSE-* ;;
    ct.speech.gsv5) set -- plugins/native/ct.speech/voice vendor/native/ort/ort.zig vendor/native/jtalk/libctjtalk.a ;;
  esac
  if [ "$pkg" != ct.speech.gsv5 ]; then
    for name in plugins/native/"${pkg%.asr}"/LICENSE-*; do cp "$name" "$dir/$(basename "$name").txt"; done
  fi
  { find "$@" tools/plugins/speech.sh -type f ! -name .DS_Store -print0 | sort -z | xargs -0 shasum -a 256
    if [ "$pkg" = ct.speech.gsv5 ]; then
      (cd "$sdk" && find api -type f ! -name .DS_Store -print0 | sort -z | xargs -0 shasum -a 256) | sed "s|  api/|  sdk/api/|"
    fi
    (cd "$dir" && find . -type f -print0 | sort -z | xargs -0 shasum -a 256); } > "$dest/$pkg.tmp"
  mv "$dest/$pkg.tmp" "$dir/SHA256SUMS.txt"
done
