// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_readonly_file.hpp"

#include <cassert>
#include <cstdlib>
#include <string>

using simpleoffice::gguf::borrow_model_file;

int main() {
    char directory[] = "/tmp/simpleoffice-gguf-fd-XXXXXX";
    assert(mkdtemp(directory));
    const std::string path = std::string(directory) + "/model";
    const std::string moved = path + ".old";
    constexpr std::size_t bytes = 48;
    const char original[bytes] = "GGUF original";
    const char replacement[bytes] = "GGUF replaced";
    int writer = open(path.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600);
    assert(writer >= 0 && write(writer, original, bytes) == bytes);
    assert(lseek(writer, 0, SEEK_SET) == 0);
    assert(!borrow_model_file(writer, bytes, bytes));
    const int reader = open(path.c_str(), O_RDONLY | O_CLOEXEC);
    assert(reader >= 0);
    assert(!borrow_model_file(-1, bytes, bytes));
    assert(!borrow_model_file(reader, bytes, bytes - 1));
    assert(!borrow_model_file(reader, bytes - 1, bytes));
    assert(lseek(reader, 1, SEEK_SET) == 1);
    assert(!borrow_model_file(reader, bytes, bytes));
    assert(lseek(reader, 0, SEEK_SET) == 0);
    int pipes[2];
    assert(pipe(pipes) == 0);
    assert(!borrow_model_file(pipes[0], bytes, bytes));
    close(pipes[0]);
    close(pipes[1]);
    assert(ftruncate(writer, bytes - 1) == 0);
    assert(!borrow_model_file(reader, bytes, bytes));
    assert(ftruncate(writer, bytes) == 0);
    close(writer);
    assert(rename(path.c_str(), moved.c_str()) == 0);
    writer = open(path.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600);
    assert(writer >= 0 && write(writer, replacement, bytes) == bytes);
    close(writer);
    {
        auto file = borrow_model_file(reader, bytes, bytes);
        assert(file && (fcntl(fileno(file.get()), F_GETFD) & FD_CLOEXEC));
        char actual[bytes]{};
        assert(fread(actual, 1, bytes, file.get()) == bytes);
        assert(std::string(actual) == "GGUF original");
    }
    assert(fcntl(reader, F_GETFD) >= 0);
    close(reader);
    assert(unlink(path.c_str()) == 0 && unlink(moved.c_str()) == 0 && rmdir(directory) == 0);
    std::puts("PASS GGUF descriptor admission, identity and ownership");
}
