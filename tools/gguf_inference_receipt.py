#!/usr/bin/env python3
"""Strict metadata-only receipt contract for isolated host/Android GGUF inference."""
import argparse
import hashlib
import json
import os
import stat
from pathlib import Path
import re
import zipfile

SOURCE = "5ddea817bd72a4963cc769c8c81ca11a7e0a6b40"
FIXTURE_REV = "0bd21da7698eaf29a0d7de3992de8a46ef624add"
FIXTURE = {
    "stories260K.bin": "b0a507e7ad0f626624f17112325e66691f9076d622e1d3274d103d00299f2696",
    "tok512.bin": "037cb335abb25d1fa9e8ecae30ed2a3a8ace9302862ebcdc05d51a6bbb10c312",
}
ASSET = "assets/fixture.gguf"
LIB = "jni/arm64-v8a/libgguf_smoke.so"
APK_LIB = "lib/arm64-v8a/libgguf_smoke.so"
PRODUCT_LIB = "jni/arm64-v8a/libsimpleoffice_gguf.so"
APK_PRODUCT_LIB = "lib/arm64-v8a/libsimpleoffice_gguf.so"
LIB_LIMIT = 128 * 1024 * 1024
HEX64 = re.compile(r"[0-9a-f]{64}", re.ASCII)
TOKEN_ID = r"(?:0|[1-9][0-9]{0,2})"
TOKEN_OUTPUT = re.compile(rf"tokens=({TOKEN_ID}(?:,{TOKEN_ID}){{0,7}});hex=((?:[0-9a-f]{{2}}){{1,1024}})", re.ASCII)


BUILD_METADATA = {
    "schema": "simpleoffice-gguf-native-acceptance-v2", "source_commit": SOURCE,
    "source_license": "MIT", "source_license_git_blob": "e7dca554bcb802f98408383a864404e3aa4eacca",
    "fixture_origin": "karpathy/tinyllamas", "fixture_revision": FIXTURE_REV,
    "fixture_license_metadata": "MIT", "fixture_input_sha256": FIXTURE,
    "ndk": "30.0.16248370", "cmake": "3.22.1", "android_ndk_min_api": 28,
    "android_runtime": "not-executed",
}
BUILD_HASH_FIELDS = (
    "fixture_gguf_sha256", "host_model_before_sha256", "host_model_after_sha256",
    "android_arm64_elf_sha256", "android_product_elf_sha256",
    "host_binary_sha256", "converter_binary_sha256",
)
BUILD_FIELDS = set(BUILD_METADATA) | set(BUILD_HASH_FIELDS) | {"source_tree", "host_generated"}


def digest_file(path, maximum):
    size = path.stat().st_size
    if not 0 < size <= maximum or not path.is_file() or path.is_symlink():
        raise ValueError("unexpected acceptance file")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def small_text(path, maximum=16384):
    if path.is_symlink() or not path.is_file():
        raise ValueError("unexpected acceptance text file")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError("unexpected acceptance text file")
        data = stream.read(maximum + 1)
    if len(data) > maximum:
        raise ValueError("acceptance text too large")
    return data.decode("ascii").replace("\r\n", "\n").replace("\r", "\n")


def token_output(value):
    match = TOKEN_OUTPUT.fullmatch(value)
    if not match or any(not 0 <= int(item) < 512 for item in match[1].split(",")):
        raise ValueError("missing or malformed generated token evidence")
    # Match the native complete-response contract, not just the hex spelling.
    try:
        decoded = bytes.fromhex(match[2]).decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise ValueError("invalid UTF-8 generated token evidence") from exc
    if "\0" in decoded:
        raise ValueError("NUL in generated token evidence")
    return value


def host_output(path):
    text = small_text(path, 4096)
    if not text.endswith("\n"):
        raise ValueError("incomplete host token marker")
    return token_output(text[:-1])


def android_output(path, host, model_hash):
    if not HEX64.fullmatch(model_hash):
        raise ValueError("invalid model digest")
    text = small_text(path)
    lines = text.splitlines()
    expected = (
        "INSTRUMENTATION_RESULT: stream=GGUF_NATIVE_OFFLINE_ACCEPTANCE_OK",
        "INSTRUMENTATION_RESULT: gguf_tokens=" + token_output(host),
        "INSTRUMENTATION_RESULT: gguf_model_sha256=" + model_hash,
        "INSTRUMENTATION_CODE: -1",
    )
    for prefix, value in zip(("INSTRUMENTATION_RESULT: stream=", "INSTRUMENTATION_RESULT: gguf_tokens=",
                              "INSTRUMENTATION_RESULT: gguf_model_sha256=", "INSTRUMENTATION_CODE: "), expected, strict=True):
        if [line for line in lines if line.startswith(prefix)] != [value]:
            raise ValueError("Android token, fixture or result marker mismatch")
    return host


def verified_host_model(stage, before, after):
    actual = digest_file(stage / ASSET, 16 * 1024 * 1024)
    if not isinstance(before, str) or not HEX64.fullmatch(before) or before != after or before != actual:
        raise ValueError("host model changed across inference or build")
    return actual


def build_receipt(stage, host, converter, source_tree, before, after):
    if not re.fullmatch(r"[0-9a-f]{40}", source_tree, re.ASCII):
        raise ValueError("invalid source tree")
    result = {**BUILD_METADATA, "source_tree": source_tree,
              "fixture_gguf_sha256": verified_host_model(stage, before, after),
              "host_model_before_sha256": before, "host_model_after_sha256": after,
              "android_arm64_elf_sha256": digest_file(stage / LIB, LIB_LIMIT),
              "android_product_elf_sha256": digest_file(stage / PRODUCT_LIB, LIB_LIMIT),
              "host_binary_sha256": digest_file(host, 128 * 1024 * 1024),
              "converter_binary_sha256": digest_file(converter, 128 * 1024 * 1024),
              "host_generated": host_output(stage / "receipt/host-output.txt")}
    (stage / "receipt/build.json").write_text(json.dumps(result, indent=2) + "\n", encoding="ascii")
    return result


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate build receipt field")
        result[key] = value
    return result


def load_build(stage):
    receipt = json.loads(small_text(stage / "receipt/build.json"), object_pairs_hook=_unique_object)
    if not isinstance(receipt, dict) or receipt.keys() != BUILD_FIELDS:
        raise ValueError("unexpected build receipt fields")
    if any(type(receipt[key]) is not type(value) or receipt[key] != value
           for key, value in BUILD_METADATA.items()):
        raise ValueError("unexpected build receipt metadata")
    if (not isinstance(receipt["source_tree"], str)
            or not re.fullmatch(r"[0-9a-f]{40}", receipt["source_tree"], re.ASCII)
            or any(not isinstance(receipt[key], str) or not HEX64.fullmatch(receipt[key])
                   for key in BUILD_HASH_FIELDS)
            or receipt["host_generated"] != host_output(stage / "receipt/host-output.txt")):
        raise ValueError("unexpected build receipt evidence")
    if receipt.get("fixture_gguf_sha256") != verified_host_model(
            stage, receipt.get("host_model_before_sha256", ""), receipt.get("host_model_after_sha256", "")):
        raise ValueError("host receipt fixture mismatch")
    return receipt


def check_apk(stage, apk):
    apk_hash = digest_file(apk, 256 * 1024 * 1024)
    receipt = load_build(stage)
    actual = {ASSET: digest_file(stage / ASSET, 16 * 1024 * 1024),
              APK_LIB: digest_file(stage / LIB, LIB_LIMIT),
              APK_PRODUCT_LIB: digest_file(stage / PRODUCT_LIB, LIB_LIMIT)}
    expected = (receipt.get("fixture_gguf_sha256"), receipt.get("android_arm64_elf_sha256"),
                receipt.get("android_product_elf_sha256"))
    if expected != (actual[ASSET], actual[APK_LIB], actual[APK_PRODUCT_LIB]):
        raise ValueError("staged fixture or native ELF changed")
    with zipfile.ZipFile(apk) as archive:
        names = archive.namelist()
        if (len(names) != len(set(names))
                or {name for name in names if name.startswith("lib/")} != {APK_LIB, APK_PRODUCT_LIB}):
            raise ValueError("unexpected packaged native ABIs")
        for name, maximum in ((ASSET, 16 * 1024 * 1024), (APK_LIB, LIB_LIMIT), (APK_PRODUCT_LIB, LIB_LIMIT)):
            info = archive.getinfo(name)
            if not 0 < info.file_size <= maximum:
                raise ValueError("oversized or empty packaged fixture")
            with archive.open(info) as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != actual[name]:
                    raise ValueError("APK fixture/ELF differs from stage")
    if digest_file(apk, 256 * 1024 * 1024) != apk_hash:
        raise ValueError("APK changed during verification")
    return apk_hash


def finish(stage, apk, before, instrumentation):
    result = load_build(stage)
    if check_apk(stage, apk) != before:
        raise ValueError("APK changed across installation")
    host = host_output(stage / "receipt/host-output.txt")
    if host != result["host_generated"]:
        raise ValueError("host evidence changed")
    actual = android_output(instrumentation, host, result["fixture_gguf_sha256"])
    result.update(android_runtime="x86_64-emulator-arm64-native-bridge", android_emulator_api=35, android_generated=actual,
                  acceptance_apk_sha256=before, android_offline_instrumentation="pass")
    (stage / "receipt/final.json").write_text(json.dumps(result, indent=2) + "\n", encoding="ascii")


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("host").add_argument("output", type=Path)
    sub.add_parser("model").add_argument("file", type=Path)
    build = sub.add_parser("build")
    for arg in ("stage", "host", "converter"):
        build.add_argument(arg, type=Path)
    build.add_argument("tree")
    build.add_argument("before")
    build.add_argument("after")
    check = sub.add_parser("check-apk")
    check.add_argument("stage", type=Path)
    check.add_argument("apk", type=Path)
    final = sub.add_parser("finish")
    final.add_argument("stage", type=Path)
    final.add_argument("apk", type=Path)
    final.add_argument("before")
    final.add_argument("instrumentation", type=Path)
    args = parser.parse_args()
    if args.action == "host":
        host_output(args.output)
    elif args.action == "model":
        print(digest_file(args.file, 16 * 1024 * 1024))
    elif args.action == "build":
        build_receipt(args.stage, args.host, args.converter, args.tree, args.before, args.after)
    elif args.action == "check-apk":
        print(check_apk(args.stage, args.apk))
    else:
        finish(args.stage, args.apk, args.before, args.instrumentation)


if __name__ == "__main__":
    main()
