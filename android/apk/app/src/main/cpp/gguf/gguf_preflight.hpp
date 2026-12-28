// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_PREFLIGHT_HPP
#define SIMPLEOFFICE_GGUF_PREFLIGHT_HPP

#include <array>
#include <cstddef>
#include <cstdint>

namespace simpleoffice::gguf {

// This is a conservative import preflight, not a model loader or proof of
// supported architecture, quantization, RAM fit, or successful inference.
// Read exactly these bytes from an explicitly selected source. Do not retain
// or allocate from untrusted counts. The later private copy must independently
// check actual length and SHA-256 before any engine opens the published file.
inline constexpr std::size_t header_bytes = 24;
using Header = std::array<std::uint8_t, header_bytes>;

enum class Status {
    header_candidate,
    truncated,
    invalid_magic,
    unsupported_version,
    invalid_counts,
    inconsistent_size,
    size_limit,
    insufficient_space,
    unavailable_limits,
};

struct Limits {
    std::uint64_t max_model_bytes;
    std::uint64_t available_storage_bytes;
    std::uint64_t storage_reserve_bytes;
    std::uint64_t max_tensors;
    std::uint64_t max_metadata_entries;
};

struct Result {
    Status status;
    std::uint32_t version = 0;
    std::uint64_t tensor_count = 0;
    std::uint64_t metadata_count = 0;
};

template <std::size_t Offset, std::size_t Count>
constexpr std::uint64_t little_endian(const Header& bytes) noexcept {
    static_assert(Count > 0 && Count <= 8 && Offset <= header_bytes - Count);
    std::uint64_t value = 0;
    for (std::size_t i = 0; i < Count; ++i) {
        value |= static_cast<std::uint64_t>(bytes[Offset + i]) << (8 * i);
    }
    return value;
}

// Only the little-endian v3 container is admitted by this initial policy.
// A candidate can still fail full GGUF validation by the pinned engine.
constexpr Result preflight(const Header& bytes, std::size_t bytes_read,
                           std::uint64_t source_size, Limits limits) noexcept {
    if (bytes_read != header_bytes || source_size < header_bytes) {
        return {Status::truncated};
    }
    if (bytes[0] != 'G' || bytes[1] != 'G' || bytes[2] != 'U' || bytes[3] != 'F') {
        return {Status::invalid_magic};
    }
    const auto version = static_cast<std::uint32_t>(little_endian<4, 4>(bytes));
    if (version != 3) {
        return {Status::unsupported_version};
    }
    if (!limits.max_model_bytes || !limits.max_tensors || !limits.max_metadata_entries) {
        return {Status::unavailable_limits};
    }
    if (source_size > limits.max_model_bytes) {
        return {Status::size_limit};
    }
    if (limits.available_storage_bytes < limits.storage_reserve_bytes ||
        source_size > limits.available_storage_bytes - limits.storage_reserve_bytes) {
        return {Status::insufficient_space};
    }
    const auto tensors = little_endian<8, 8>(bytes);
    const auto metadata = little_endian<16, 8>(bytes);
    if (!tensors || tensors > limits.max_tensors || metadata > limits.max_metadata_entries) {
        return {Status::invalid_counts};
    }
    // A lower bound only: metadata key length + type + smallest scalar, and
    // tensor name length + dimension count + type + offset. Full descriptors,
    // alignment, tensor data and architecture still require engine validation.
    constexpr std::uint64_t minimum_metadata_entry = 13;
    constexpr std::uint64_t minimum_tensor_entry = 24;
    auto remaining = source_size - header_bytes;
    if (metadata > remaining / minimum_metadata_entry) {
        return {Status::inconsistent_size};
    }
    remaining -= metadata * minimum_metadata_entry;
    if (tensors > remaining / minimum_tensor_entry) {
        return {Status::inconsistent_size};
    }
    return {Status::header_candidate, version, tensors, metadata};
}

} // namespace simpleoffice::gguf

#endif // SIMPLEOFFICE_GGUF_PREFLIGHT_HPP
