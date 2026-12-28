// SPDX-License-Identifier: GPL-3.0-or-later
// Host-only acceptance: stdin supplies a synthetic header and bounded body.
// This is not a loader, executable model, JNI entry point or APK source list.
#include "gguf_preflight.hpp"

#include <charconv>
#include <iostream>
#include <string_view>

namespace {
using namespace simpleoffice::gguf;

bool parse_limit(const char* value, std::uint64_t& out) {
    const std::string_view text(value);
    const auto parsed = std::from_chars(text.data(), text.data() + text.size(), out);
    return parsed.ec == std::errc{} && parsed.ptr == text.data() + text.size();
}

const char* status_name(Status value) {
    switch (value) {
    case Status::header_candidate: return "header_candidate";
    case Status::truncated: return "truncated";
    case Status::invalid_magic: return "invalid_magic";
    case Status::unsupported_version: return "unsupported_version";
    case Status::invalid_counts: return "invalid_counts";
    case Status::inconsistent_size: return "inconsistent_size";
    case Status::size_limit: return "size_limit";
    case Status::insufficient_space: return "insufficient_space";
    case Status::unavailable_limits: return "unavailable_limits";
    }
    return "unexpected_status";
}
} // namespace

int main(int argc, char** argv) {
    if (argc != 6) return 2;
    Limits limits{};
    if (!parse_limit(argv[1], limits.max_model_bytes) ||
        !parse_limit(argv[2], limits.available_storage_bytes) ||
        !parse_limit(argv[3], limits.storage_reserve_bytes) ||
        !parse_limit(argv[4], limits.max_tensors) ||
        !parse_limit(argv[5], limits.max_metadata_entries)) return 2;
    Header header{};
    std::cin.read(reinterpret_cast<char*>(header.data()), header.size());
    const auto read = static_cast<std::size_t>(std::cin.gcount());
    std::uint64_t size = read;
    // Never process arbitrary files; only consume bounded synthetic test input.
    std::array<char, 256> rest{};
    while (std::cin) {
        std::cin.read(rest.data(), rest.size());
        size += static_cast<std::uint64_t>(std::cin.gcount());
        if (size > 4096) return 3;
    }
    if (!std::cin.eof() || std::cin.bad()) return 4;
    const auto result = preflight(header, read, size, limits);
    std::cout << status_name(result.status) << ' ' << result.version << ' '
              << result.tensor_count << ' ' << result.metadata_count << '\n';
    return 0;
}
