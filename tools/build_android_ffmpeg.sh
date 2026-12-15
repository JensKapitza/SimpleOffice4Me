#!/usr/bin/env bash
# Build the fixed, local-file-only FFmpeg profile with the Android NDK.
set -euo pipefail

[[ $# == 3 ]] || { echo "Usage: $0 NDK_ROOT {arm64-v8a|x86_64} OUTPUT_DIR" >&2; exit 64; }
ndk=$(realpath "$1")
output=$(realpath -m "$3")
case "$2" in
  arm64-v8a) arch=aarch64; target=aarch64-linux-android; machine=AArch64 ;;
  x86_64) arch=x86_64; target=x86_64-linux-android; machine=X86-64 ;;
  *) echo 'Unreviewed Android ABI' >&2; exit 64 ;;
esac
[[ ! -e "$output" && ! -L "$output" ]] || { echo 'Output already exists' >&2; exit 64; }
bin="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin"
cc="$bin/$target"24-clang
[[ -x "$cc" && -x "$bin/llvm-readelf" ]]
version=9.1
fingerprint=FCF986EA15E6E293A5644F10B4322F04D67658D8
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
mkdir -m 700 keys stage
archive="ffmpeg-$version.tar.xz"
fetch() {
  curl --fail --silent --show-error --proto '=https' --tlsv1.2 --max-time 120 \
    --max-filesize "$3" --output "$2" "https://ffmpeg.org/$1"
}
fetch "releases/$archive" "$archive" 33554432
fetch "releases/$archive.asc" "$archive.asc" 65536
fetch 'ffmpeg-devel.asc' signer.asc 65536
gpg --no-options --homedir "$work/keys" --batch --import signer.asc
gpg --no-options --homedir "$work/keys" --batch --status-fd 1 \
  --verify "$archive.asc" "$archive" > signature.status
awk -v fingerprint="$fingerprint" '
  $2 == "VALIDSIG" && $3 == fingerprint { valid=1 }
  END { exit !valid }
' signature.status
sha256sum "$archive"
tar --extract --xz --file="$archive" --no-same-owner --no-same-permissions
cd "ffmpeg-$version"
# The shared libraries remain separate. No network protocols, GPL/nonfree flags,
# hardware SDKs discovered on the host, or SDL/ffplay are enabled.
./configure --prefix="$work/install" --target-os=android --arch="$arch" \
  --enable-cross-compile --cc="$cc" --ld="$cc" \
  --ar="$bin/llvm-ar" --nm="$bin/llvm-nm" --ranlib="$bin/llvm-ranlib" --strip="$bin/llvm-strip" \
  --disable-autodetect --disable-gpl --disable-nonfree --disable-version3 --disable-network --disable-protocols --enable-protocol=file,pipe \
  --disable-doc --disable-debug --disable-asm --disable-ffplay --disable-avdevice \
  --enable-shared --disable-static --enable-pic --extra-ldflags='-Wl,-z,max-page-size=16384'
make -j "$(nproc)"
make install
for executable in ffmpeg ffprobe; do
  source="$work/install/bin/$executable"
  "$bin/llvm-readelf" -h "$source" | grep -Eq "Machine:.*$machine"
  "$bin/llvm-readelf" -l "$source" | grep -F 'Requesting program interpreter: /system/bin/linker64'
  install -m 0755 "$source" "$work/stage/$executable"
done
for source in "$work/install/lib/"lib*.so; do
  [[ -f "$source" ]] || continue
  soname=$("$bin/llvm-readelf" -d "$source" | sed -n 's/^.*Library soname: \[\(lib[a-z0-9_]*\.so\.[0-9]*\)\]$/\1/p')
  [[ -n "$soname" ]]
  install -m 0755 "$source" "$work/stage/$soname"
done
[[ -f "$work/stage/libavcodec.so.63" && -f "$work/stage/libavformat.so.63" ]]
mkdir -- "$output"
cp -R "$work/stage/." "$output/"
