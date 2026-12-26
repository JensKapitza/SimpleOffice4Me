"""Generate or verify a deterministic, scoped CycloneDX Android media SBOM.

Versions are the trusted build recipe pins, not inferred from arbitrary ELF
bytes. The signed release evidence gate verifies the APK and source bundles
before calling this module. This supplements, not replaces, Python/Gradle SBOMs.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import zipfile

NAME = "SimpleOffice4Me-Android-native-media.cdx.json"
MAX_MEMBER = 128 * 1024 * 1024
MAX_TOTAL = 512 * 1024 * 1024
ABI = "lib/arm64-v8a/"
OCR_CMAKE = "android/apk/app/src/main/cpp/CMakeLists.txt"
FF_RECIPE = "tools/build_android_ffmpeg.sh"
PIPER_RECIPE = "tools/build_android_piper.sh"
ORT_RECIPE = "tools/fetch_android_piper_onnx.sh"
MODEL_RECIPE = "tools/prepare_android_ocr_models.py"
SOURCE_NAMES = (
    "SimpleOffice4Me-Android-FFmpeg-source.tar",
    "SimpleOffice4Me-Android-FFmpeg-source.SHA256SUMS",
    "SimpleOffice4Me-Android-Piper-source.tar.gz",
    "SimpleOffice4Me-Android-Piper-source.json",
)
# Changing a recipe pin requires reviewing this scope's component metadata.
PINS = (
    ("FFmpeg", "9.1", "ffmpeg.org", "", FF_RECIPE, "version=9.1", "LGPL-2.1-or-later"),
    ("Tesseract", "5.5.5", "github.com/tesseract-ocr/tesseract", "4292f6890aa86ef64eba32090358f40f69dd6d28", OCR_CMAKE, "pinned_source(ocr_core", "Apache-2.0"),
    ("Leptonica", "1.87.0", "github.com/DanBloomberg/leptonica", "13275a278eb55b5746e33f95fbf5a2c8f604b3ab", OCR_CMAKE, "pinned_source(ocr_lept", "BSD-2-Clause"),
    ("cpu_features", "0.11.0", "github.com/google/cpu_features", "81d13c49649f0714dd41fb56bb246398b6584085", OCR_CMAKE, "pinned_source(ocr_cpu", "Apache-2.0"),
    ("Piper", "1.8.0", "github.com/OHF-Voice/piper1-gpl", "639388b6317fc4731e91d53da42aea68fd4166ff", PIPER_RECIPE, "checkout piper", "GPL-3.0-or-later"),
    ("eSpeak NG", "212928b394a96e8fd2096616bfd54e17845c48f6", "github.com/espeak-ng/espeak-ng", "212928b394a96e8fd2096616bfd54e17845c48f6", PIPER_RECIPE, "checkout espeak", "GPL-3.0-or-later"),
    ("ONNX Runtime", "1.30.0", "github.com/microsoft/onnxruntime", "f2c39fe2f838cf35ce7da92824f5a5e3ee6e88a7", PIPER_RECIPE, "ort_source=", "MIT"),
    ("tessdata_fast", "4.1.0", "github.com/tesseract-ocr/tessdata_fast", "65727574dfcd264acbb0c3e07860e4e9e9b22185", MODEL_RECIPE, "COMMIT =", "Apache-2.0"),
)
FF_LIBS = ("libffmpeg_tool.so", "libffprobe_tool.so", *(f"libsoffmpeg_{name}.so" for name in ("avcodec", "avfilter", "avformat", "avutil", "swresample", "swscale")))
MEMBERS = {
    **{ABI + name: ("FFmpeg",) for name in FF_LIBS},
    ABI + "libsimpleoffice_ocr.so": ("Tesseract", "Leptonica", "cpu_features"),
    ABI + "libsimpleoffice_piper.so": ("Piper", "eSpeak NG", "ONNX Runtime"),
    ABI + "libonnxruntime.so": ("ONNX Runtime",),
    "assets/android-piper/espeak-data-v1.bundle": ("eSpeak NG",),
    **{f"assets/android-ocr/tessdata/{name}.traineddata": ("tessdata_fast",) for name in ("deu", "eng")},
}
NOTICES = (
    *(f"assets/android-ffmpeg/{n}" for n in ("COPYING.LGPLv2.1", "LICENSE.md", "SHA256SUMS")),
    *(f"assets/android-piper/licenses/{n}" for n in ("Piper-COPYING", "eSpeak-NG-COPYING", "ONNX-LICENSE", "ONNX-ThirdPartyNotices.txt", "versions.txt")),
    *(f"assets/simpleoffice/licenses/android-ocr/{n}.txt" for n in ("CPU-FEATURES-APACHE-2.0", "LEPTONICA-BSD-2-CLAUSE", "LLVM-LIBCXX-APACHE-2.0-WITH-LLVM-EXCEPTIONS", "LLVM-LIBCXXABI-APACHE-2.0-WITH-LLVM-EXCEPTIONS", "LLVM-LIBUNWIND-APACHE-2.0-WITH-LLVM-EXCEPTIONS", "TESSERACT-APACHE-2.0")),
    "assets/android-ocr/licenses/TESSDATA-FAST-APACHE-2.0.txt",
)


def sha(path):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= 2 * 1024**3:
        raise ValueError(f"Invalid evidence file: {path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hashes(digest):
    return [{"alg": "SHA-256", "content": digest}]


def prop(name, value):
    return {"name": "simpleoffice:" + name, "value": value}


def build(apk, directory, checkout, commit):
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Invalid trusted checkout SHA")
    apk_hash = sha(apk)
    root = "urn:sha256:" + apk_hash
    refs = {name: "native:" + name.lower().replace(" ", "-") for name, *_ in PINS}
    components, edges = [], []
    for name, version, upstream, revision, recipe, marker, license_id in PINS:
        lines = (checkout / recipe).read_text(encoding="utf-8").splitlines()
        matches = [line for line in lines if line.startswith(marker)]
        if len(matches) != 1 or (revision and revision not in matches[0]):
            raise ValueError(f"Review changed build pin for {name}")
        if name == "FFmpeg" and matches[0] != "version=9.1":
            raise ValueError("Review changed FFmpeg version")
        if name in {"Tesseract", "Leptonica", "cpu_features", "Piper", "tessdata_fast"} and version not in matches[0]:
            raise ValueError(f"Review changed declared version for {name}")
        if name == "ONNX Runtime":
            ort = (checkout / ORT_RECIPE).read_text(encoding="utf-8")
            if "ort_version=1.30.0\n" not in ort or "ort_sha=e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1\n" not in ort:
                raise ValueError("Review changed ONNX AAR pin")
        properties = [prop("build-recipe", recipe), prop("recipe-sha256", sha(checkout / recipe)), prop("version-evidence", "trusted build pin")]
        if revision:
            properties.append(prop("upstream-revision", revision))
        if name == "ONNX Runtime":
            properties += [prop("aar-sha256-pin", "e7fb945e402205f6db858d65bb78d2bdb0812317b383976c9e3bceb4862c73f1"),
                           prop("aar-recipe-sha256", sha(checkout / ORT_RECIPE))]
        components.append({"type": "library", "bom-ref": refs[name], "name": name, "version": version,
                           "externalReferences": [{"type": "vcs" if revision else "website", "url": "https://" + upstream}],
                           "licenses": [{"license": {"id": license_id}}], "properties": properties})
        edges.append({"ref": refs[name], "dependsOn": []})
    file_refs = []
    with zipfile.ZipFile(apk) as archive:
        entries = [e for e in archive.infolist() if not e.is_dir()]
        if len({e.filename for e in entries}) != len(entries):
            raise ValueError("Duplicate APK entry")
        size = 0
        for path in sorted((*MEMBERS, *NOTICES)):
            entry = archive.getinfo(path)
            size += entry.file_size
            if not 0 < entry.file_size <= MAX_MEMBER or size > MAX_TOTAL:
                raise ValueError("Native inventory exceeds size budget")
            with archive.open(entry) as source:
                digest = hashlib.file_digest(source, "sha256").hexdigest()
            ref = "apk:" + path
            file_refs.append(ref)
            components.append({"type": "file", "bom-ref": ref, "name": path, "hashes": hashes(digest),
                               "properties": [prop("apk-member-size", str(entry.file_size)),
                                              prop("role", "native-media" if path in MEMBERS else "notice")]})
            edges.append({"ref": ref, "dependsOn": [refs[n] for n in MEMBERS.get(path, ())]})
    companions = []
    for name in SOURCE_NAMES:
        path = directory / name
        companions.append(prop("companion-sha256:" + name, sha(path)))
    if sha(apk) != apk_hash:
        raise ValueError("APK changed while inventorying")
    metadata = {"type": "application", "name": apk.name, "bom-ref": root, "hashes": hashes(apk_hash),
                "properties": [prop("scope", "Android ARM64 native media only; Python, Gradle and other native dependencies are outside scope"),
                               prop("checkout", commit), *companions]}
    return {"bomFormat": "CycloneDX", "specVersion": "1.6", "version": 1,
            "metadata": {"component": metadata}, "components": components,
            "dependencies": [{"ref": root, "dependsOn": file_refs}, *edges],
            "compositions": [{"aggregate": "incomplete", "assemblies": [root]}]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("stage", "verify"))
    parser.add_argument("apk", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--trusted-checkout", type=Path, required=True)
    parser.add_argument("--commit", required=True)
    args = parser.parse_args()
    try:
        expected = (json.dumps(build(args.apk, args.directory, args.trusted_checkout, args.commit),
                               indent=2, ensure_ascii=False) + "\n").encode()
        target = args.directory / NAME
        if args.mode == "stage":
            with target.open("xb") as stream:
                stream.write(expected)
        elif target.is_symlink() or not target.is_file() or target.stat().st_size != len(expected) or target.read_bytes() != expected:
            raise ValueError("Native media SBOM does not match verified APK and source evidence")
    except (OSError, ValueError, KeyError, zipfile.BadZipFile) as exc:
        parser.exit(1, f"Native media SBOM validation failed: {exc}\n")


if __name__ == "__main__":
    main()
