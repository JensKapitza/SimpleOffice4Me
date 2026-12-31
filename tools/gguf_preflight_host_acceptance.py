#!/usr/bin/env python3
"""Compile and execute native-only GGUF header preflight with synthetic stdin.

Explicit host test; not Android packaging, model parsing or actual inference.
No external source retrieval or real model/user files.
"""
from pathlib import Path
import struct
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
CPP = ROOT / "android/apk/app/src/main/cpp/gguf"
LIMITS = (1024, 2048, 1024, 16, 16)
MAX_U64 = (1 << 64) - 1


def fixture(*, size=1024, version=3, tensors=1, metadata=1, magic=b"GGUF"):
    header = struct.pack("<4sIQQ", magic, version, tensors, metadata)
    return (header + b"\x00" * max(size - len(header), 0))[:size]


def run():
    cases = (
        ("exact limits", fixture(), LIMITS, "header_candidate 3 1 1"),
        ("zero metadata", fixture(metadata=0), LIMITS, "header_candidate 3 1 0"),
        ("empty", b"", LIMITS, "truncated 0 0 0"),
        ("short header", fixture(size=23), LIMITS, "truncated 0 0 0"),
        ("magic", fixture(magic=b"BAD!"), LIMITS, "invalid_magic 0 0 0"),
        ("v2", fixture(version=2), LIMITS, "unsupported_version 0 0 0"),
        ("wrong endian", fixture(version=0x03000000), LIMITS, "unsupported_version 0 0 0"),
        ("over model size", fixture(size=1025), LIMITS, "size_limit 0 0 0"),
        ("one byte less storage", fixture(), (1024, 2047, 1024, 16, 16), "insufficient_space 0 0 0"),
        ("reserve underflow", fixture(), (1024, 1, 2, 16, 16), "insufficient_space 0 0 0"),
        ("unknown model bound", fixture(), (0, 2048, 1024, 16, 16), "unavailable_limits 0 0 0"),
        ("unknown tensor bound", fixture(), (1024, 2048, 1024, 0, 16), "unavailable_limits 0 0 0"),
        ("unknown metadata bound", fixture(), (1024, 2048, 1024, 16, 0), "unavailable_limits 0 0 0"),
        ("zero tensors", fixture(tensors=0), LIMITS, "invalid_counts 0 0 0"),
        ("tensor limit", fixture(tensors=17), LIMITS, "invalid_counts 0 0 0"),
        ("metadata limit", fixture(metadata=17), LIMITS, "invalid_counts 0 0 0"),
        ("descriptor lower bound", fixture(size=60), LIMITS, "inconsistent_size 0 0 0"),
        ("descriptor exact bound only", fixture(size=61), LIMITS, "header_candidate 3 1 1"),
        ("metadata overflow", fixture(metadata=MAX_U64), (MAX_U64, MAX_U64, 0, MAX_U64, MAX_U64), "inconsistent_size 0 0 0"),
        ("tensor overflow", fixture(tensors=MAX_U64, metadata=0), (MAX_U64, MAX_U64, 0, MAX_U64, MAX_U64), "inconsistent_size 0 0 0"),
    )
    with tempfile.TemporaryDirectory(prefix="gguf-preflight-host-") as temp:
        temp = Path(temp)
        flags = ["c++", "-std=c++17", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-O2"]
        descriptor_binary = temp / "descriptor"
        subprocess.run([*flags, str(CPP / "gguf_readonly_file_acceptance.cpp"), "-o", str(descriptor_binary)], check=True, timeout=30)
        subprocess.run([str(descriptor_binary)], check=True, timeout=5)
        header_binary = temp / "descriptor-header"
        subprocess.run([*flags, str(CPP / "gguf_descriptor_preflight_acceptance.cpp"),
                        "-o", str(header_binary)], check=True, timeout=30)
        subprocess.run([str(header_binary)], check=True, timeout=5)
        stop_binary = temp / "stop"
        subprocess.run([*flags, "-pthread", str(CPP / "gguf_inference_stop_acceptance.cpp"),
                        "-o", str(stop_binary)], check=True, timeout=30)
        subprocess.run([str(stop_binary)], check=True, timeout=5)
        gate_binary = temp / "request-gate"
        subprocess.run([*flags, "-pthread", str(CPP / "gguf_request_gate_acceptance.cpp"),
                        "-o", str(gate_binary)], check=True, timeout=30)
        subprocess.run([str(gate_binary)], check=True, timeout=5)
        memory_binary = temp / "memory"
        subprocess.run([*flags, str(CPP / "gguf_memory_admission_acceptance.cpp"),
                        "-o", str(memory_binary)], check=True, timeout=30)
        subprocess.run([str(memory_binary)], check=True, timeout=5)
        input_binary = temp / "model-input"
        subprocess.run([*flags, str(CPP / "gguf_model_input_acceptance.cpp"),
                        "-o", str(input_binary)], check=True, timeout=30)
        subprocess.run([str(input_binary)], check=True, timeout=5)
        text_binary = temp / "text-request"
        subprocess.run([*flags, str(CPP / "gguf_text_request_acceptance.cpp"),
                        "-o", str(text_binary)], check=True, timeout=30)
        subprocess.run([str(text_binary)], check=True, timeout=5)
        static_binary = temp / "static"
        runtime_binary = temp / "runtime"
        subprocess.run([*flags, str(CPP / "gguf_preflight_acceptance.cpp"), "-o", str(static_binary)], check=True, timeout=30)
        subprocess.run([str(static_binary)], check=True, timeout=5)
        subprocess.run([*flags, str(CPP / "gguf_preflight_runtime_acceptance.cpp"), "-o", str(runtime_binary)], check=True, timeout=30)
        for name, body, limits, expected in cases:
            args = [str(runtime_binary), *map(str, limits)]
            completed = subprocess.run(args, input=body, capture_output=True, check=True, timeout=5)
            if completed.stdout.decode().strip() != expected:
                raise AssertionError(f"{name}: {completed.stdout!r} != {expected!r}")
            print(f"PASS {name}: {expected}")
        for limits, body, expected in ((("-1", *LIMITS[1:]), fixture(), 2),
                                      ((str(MAX_U64 + 1), *LIMITS[1:]), fixture(), 2),
                                      (LIMITS, fixture(size=4097), 3)):
            actual = subprocess.run([str(runtime_binary), *map(str, limits)], input=body, capture_output=True, timeout=5)
            if actual.returncode != expected:
                raise AssertionError(f"invalid harness input: {actual.returncode} != {expected}")
        print(f"PASS {len(cases)} native runtime statuses + 3 malformed harness inputs + static acceptance")


if __name__ == "__main__":
    run()
