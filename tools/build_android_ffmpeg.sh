#!/usr/bin/env bash
# Build the fixed, local-file-only FFmpeg profile with the Android NDK.
set -euo pipefail

[[ $# == 3 ]] || { echo "Usage: $0 NDK_ROOT {arm64-v8a|x86_64} OUTPUT_DIR" >&2; exit 64; }
script_dir=$(dirname "$(realpath "$0")")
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
  --enable-zlib --enable-encoder=png \
  --disable-doc --disable-debug --disable-asm --disable-ffplay --disable-avdevice \
  --enable-shared --disable-static --enable-pic --extra-ldflags='-Wl,-z,max-page-size=16384'
# The video preview extracts PNG frames. With autodetection disabled, a build
# without the NDK's libz can otherwise compile and only fail after installation.
if ! grep -Fxq '#define CONFIG_ZLIB 1' config.h ||
   ! grep -Fxq '#define CONFIG_PNG_ENCODER 1' config_components.h; then
  echo 'Android FFmpeg requires NDK zlib and the PNG encoder for video previews.' >&2
  exit 1
fi
make -j "$(nproc)"
make install
for executable in ffmpeg ffprobe; do
  source="$work/install/bin/$executable"
  # Drain llvm-readelf before testing a match; grep -q can close the pipe
  # early and make llvm-readelf fail under pipefail even for the right ABI.
  [[ -f "$source" ]] || { printf 'Missing Android executable: %s\n' "$source" >&2; exit 1; }
  header=$("$bin/llvm-readelf" -h "$source") || { printf 'Cannot inspect Android ELF header: %s\n' "$source" >&2; exit 1; }
  if ! grep -Eq "Machine:.*$machine" <<< "$header"; then
    printf 'Unexpected Android executable ABI for %s:\n%s\n' "$source" "$header" >&2
    exit 1
  fi
  program_headers=$("$bin/llvm-readelf" -l "$source") || { printf 'Cannot inspect Android program headers: %s\n' "$source" >&2; exit 1; }
  if ! grep -Eq 'Requesting program interpreter: /system/bin/linker64\]?[[:space:]]*$' <<< "$program_headers"; then
    printf 'Unexpected Android interpreter for %s:\n%s\n' "$source" "$program_headers" >&2
    exit 1
  fi
  printf 'Verified Android executable: %s (%s)\n' "$executable" "$machine"
  install -m 0755 "$source" "$work/stage/$executable"
done
# FFmpeg's Android configure branch installs literal libav*.so filenames and
# assigns their unversioned names as SONAMEs (not Linux's libav*.so.MAJOR).
for component in avcodec avformat avfilter avutil swresample swscale; do
  name="lib$component.so"
  source="$work/install/lib/$name"
  [[ -f "$source" && ! -L "$source" ]]
  soname=$("$bin/llvm-readelf" -d "$source" | sed -n 's/^.*Library soname: \[\(lib[a-z0-9_]*\.so\)\]$/\1/p')
  [[ "$soname" == "$name" ]]
  install -m 0755 "$source" "$work/stage/$name"
done
# This compliance bundle is separate from the ELF files used for jniLibs.
# Any distribution must publish it plus applicable notices and SBOMs.
mkdir -m 755 "$work/stage/source"
install -m 0644 "$work/$archive" "$work/$archive.asc" "$work/signer.asc" \
  "$work/ffmpeg-$version/COPYING.LGPLv2.1" "$work/ffmpeg-$version/LICENSE.md" \
  "$script_dir/build_android_ffmpeg.sh" "$script_dir/stage_android_ffmpeg_jnilibs.sh" \
  "$work/stage/source/"
(cd "$work/stage/source" && sha256sum -- "$archive" > SHA256SUMS)
mkdir -- "$output"
cp -R "$work/stage/." "$output/"
