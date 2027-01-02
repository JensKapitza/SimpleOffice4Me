// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_descriptor_preflight.hpp"
#include "gguf_readonly_file.hpp"
#include <cassert>
#include <cstdlib>

using namespace simpleoffice::gguf;

int main() {
    char path[] = "/tmp/simpleoffice-gguf-header-XXXXXX";
    const int writer = mkstemp(path);
    assert(writer >= 0);
    constexpr std::uint64_t bytes = 64;
    Header header{'G', 'G', 'U', 'F', 3};
    header[8] = 1;
    header[16] = 1;
    assert(ftruncate(writer, bytes) == 0);
    assert(pwrite(writer, header.data(), header.size(), 0) == static_cast<ssize_t>(header.size()));
    const int reader = open(path, O_RDONLY | O_CLOEXEC);
    assert(reader >= 0 && unlink(path) == 0);
    auto file = borrow_model_file(reader, bytes, bytes);
    assert(file && admits_descriptor_header(fileno(file.get()), bytes, bytes));
    assert(lseek(reader, 0, SEEK_CUR) == 0);
    assert(!admits_descriptor_header(fileno(file.get()), bytes - 1, bytes));
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes - 1));
    assert(!admits_descriptor_header(-1, bytes, bytes));
    const auto set_byte = [writer](off_t at, std::uint8_t value) {
        assert(pwrite(writer, &value, 1, at) == 1);
    };
    set_byte(0, 'X');
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes));
    set_byte(0, 'G');
    set_byte(4, 2);
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes));
    set_byte(4, 3);
    set_byte(8, 0);
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes));
    set_byte(8, 1);
    set_byte(16, 4);
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes));
    set_byte(16, 1);
    set_byte(19, 255);
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes));
    set_byte(19, 0);
    assert(ftruncate(writer, 23) == 0);
    assert(!admits_descriptor_header(fileno(file.get()), bytes, bytes));
    assert(ftruncate(writer, bytes) == 0);
    assert(pwrite(writer, header.data(), header.size(), 0) == static_cast<ssize_t>(header.size()));
    assert(admits_descriptor_header(fileno(file.get()), bytes, bytes));
    assert(lseek(reader, 0, SEEK_CUR) == 0);
    assert(fgetc(file.get()) == 'G');
    close(reader);
    close(writer);
    std::puts("PASS GGUF descriptor header admission and unchanged caller offset");
}
