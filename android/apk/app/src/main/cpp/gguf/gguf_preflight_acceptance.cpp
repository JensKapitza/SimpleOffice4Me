// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_preflight.hpp"

#include <limits>
using namespace simpleoffice::gguf;

constexpr Header sample(std::uint32_t version = 3, std::uint64_t tensors = 1,
                        std::uint64_t metadata = 1) {
    Header bytes{'G', 'G', 'U', 'F'};
    for (std::size_t i = 0; i < 4; ++i) {
        bytes[4 + i] = static_cast<std::uint8_t>(version >> (8 * i));
    }
    for (std::size_t i = 0; i < 8; ++i) {
        bytes[8 + i] = static_cast<std::uint8_t>(tensors >> (8 * i));
        bytes[16 + i] = static_cast<std::uint8_t>(metadata >> (8 * i));
    }
    return bytes;
}
constexpr Limits limits{1024, 2048, 1024, 16, 16};
constexpr auto candidate = preflight(sample(), header_bytes, 1024, limits);
static_assert(candidate.status == Status::header_candidate);
static_assert(candidate.version == 3 && candidate.tensor_count == 1 && candidate.metadata_count == 1);
static_assert(preflight(sample(), 23, 1024, limits).status == Status::truncated);
static_assert(preflight(sample(), 24, 23, limits).status == Status::truncated);
static_assert(preflight(Header{}, 24, 1024, limits).status == Status::invalid_magic);
static_assert(preflight(sample(2), 24, 1024, limits).status == Status::unsupported_version);
static_assert(preflight(sample(0x03000000), 24, 1024, limits).status == Status::unsupported_version);
static_assert(preflight(sample(), 24, 1025, limits).status == Status::size_limit);
static_assert(preflight(sample(), 24, 1024, Limits{1024, 2047, 1024, 16, 16}).status ==
              Status::insufficient_space);
static_assert(preflight(sample(), 24, 1024, Limits{1024, 1, 2, 16, 16}).status ==
              Status::insufficient_space);
static_assert(preflight(sample(), 24, 1024, Limits{0, 2048, 1024, 16, 16}).status ==
              Status::unavailable_limits);
static_assert(preflight(sample(3, 0), 24, 1024, limits).status == Status::invalid_counts);
static_assert(preflight(sample(3, 17), 24, 1024, limits).status == Status::invalid_counts);
static_assert(preflight(sample(3, 1, 17), 24, 1024, limits).status == Status::invalid_counts);
static_assert(preflight(sample(3, 1, 1), 24, 60, limits).status == Status::inconsistent_size);
constexpr auto huge = std::numeric_limits<std::uint64_t>::max();
static_assert(preflight(sample(3, huge, huge), 24, huge, Limits{huge, huge, 0, huge, huge}).status ==
              Status::inconsistent_size);
static_assert(preflight(sample(), 24, 1024, Limits{huge, huge, huge, 16, 16}).status ==
              Status::insufficient_space);

int main() { return 0; }
