// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_DESCRIPTOR_PREFLIGHT_HPP
#define SIMPLEOFFICE_GGUF_DESCRIPTOR_PREFLIGHT_HPP

#include "gguf_preflight.hpp"
#include <cerrno>
#include <sys/stat.h>
#include <unistd.h>

namespace simpleoffice::gguf {
// Recheck the bounded header on the same borrowed regular descriptor that
// the engine will consume. Positional reads do not change its shared offset.
// This does not rehash the model or prove tensor/architecture compatibility.
inline bool admits_descriptor_header(int fd, std::uint64_t expected_bytes,
                                     std::uint64_t maximum_bytes) noexcept {
    struct stat info{};
    if (fd < 0 || expected_bytes < header_bytes || expected_bytes > maximum_bytes
            || fstat(fd, &info) != 0 || !S_ISREG(info.st_mode) || info.st_size < 0
            || static_cast<std::uint64_t>(info.st_size) != expected_bytes) return false;
    Header header{};
    std::size_t done = 0;
    while (done < header.size()) {
        const auto read = pread(fd, header.data() + done, header.size() - done,
                                static_cast<off_t>(done));
        if (read < 0 && errno == EINTR) continue;
        if (read <= 0) return false;
        done += static_cast<std::size_t>(read);
    }
    // Same count ceiling as private Java import. Storage was already admitted;
    // here the exact existing file length is the available byte budget.
    constexpr std::uint64_t maximum_count = 1'000'000;
    return preflight(header, done, expected_bytes,
                     Limits{maximum_bytes, expected_bytes, 0, maximum_count, maximum_count}).status
           == Status::header_candidate;
}
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_DESCRIPTOR_PREFLIGHT_HPP
