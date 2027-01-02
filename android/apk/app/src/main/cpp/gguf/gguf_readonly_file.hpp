// SPDX-License-Identifier: GPL-3.0-or-later
#ifndef SIMPLEOFFICE_GGUF_READONLY_FILE_HPP
#define SIMPLEOFFICE_GGUF_READONLY_FILE_HPP

#include <cstdint>
#include <cstdio>
#include <fcntl.h>
#include <memory>
#include <sys/stat.h>
#include <unistd.h>

namespace simpleoffice::gguf {
struct CloseFile {
    void operator()(std::FILE* file) const noexcept { std::fclose(file); }
};
using ReadonlyFile = std::unique_ptr<std::FILE, CloseFile>;

// Borrow a verified, exclusively used descriptor at offset zero. The duplicate
// shares its offset; the caller must not seek, read or close it concurrently.
// This validates descriptor type/size, not GGUF bytes or available model RAM.
inline ReadonlyFile borrow_model_file(int fd, std::uint64_t expected_bytes,
                                     std::uint64_t maximum_bytes) noexcept {
    ReadonlyFile result;
    if (fd < 0 || expected_bytes < 24 || expected_bytes > maximum_bytes) return result;
    const int copy = fcntl(fd, F_DUPFD_CLOEXEC, 0);
    if (copy < 0) return result;
    struct stat info{};
    const int flags = fcntl(copy, F_GETFL);
    if (flags >= 0 && (flags & O_ACCMODE) == O_RDONLY && fstat(copy, &info) == 0
            && S_ISREG(info.st_mode) && info.st_size >= 0
            && static_cast<std::uint64_t>(info.st_size) == expected_bytes
            && lseek(copy, 0, SEEK_CUR) == 0) {
        result.reset(fdopen(copy, "rb"));
    }
    if (!result) close(copy);
    return result;
}
} // namespace simpleoffice::gguf
#endif // SIMPLEOFFICE_GGUF_READONLY_FILE_HPP
