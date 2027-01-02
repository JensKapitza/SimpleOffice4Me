// SPDX-License-Identifier: GPL-3.0-or-later
#include "gguf_model_input.hpp"
#include <cassert>
#include <cstdlib>

using namespace simpleoffice::gguf;

int main() {
    char path[] = "/tmp/simpleoffice-gguf-input-XXXXXX";
    const int writer = mkstemp(path);
    assert(writer >= 0);
    constexpr std::uint64_t bytes = 64;
    constexpr std::uint64_t work = 128ULL * 1024 * 1024;
    constexpr auto reserve = minimum_model_reserve;
    constexpr auto budget = bytes + work + reserve;
    Header header{'G', 'G', 'U', 'F', 3};
    header[8] = 1;
    header[16] = 1;
    assert(ftruncate(writer, bytes) == 0);
    assert(pwrite(writer, header.data(), header.size(), 0) == static_cast<ssize_t>(header.size()));
    const int reader = open(path, O_RDONLY | O_CLOEXEC);
    assert(reader >= 0 && unlink(path) == 0);
    InferenceStop live(InferenceStop::Clock::now() + std::chrono::minutes(1));
    InferenceStop expired(InferenceStop::Clock::now());
    InferenceStop canceled(InferenceStop::Clock::now() + std::chrono::minutes(1));
    canceled.request();
    assert(!open_model_input(reader, bytes, bytes, budget, reserve, work, expired));
    assert(!open_model_input(reader, bytes, bytes, budget, reserve, work, canceled));
    assert(!open_model_input(reader, bytes, bytes, budget, reserve - 1, work, live));
    assert(!open_model_input(reader, bytes, bytes, budget - 1, reserve, work, live));
    assert(!open_model_input(reader, bytes, bytes, budget, reserve, 0, live));
    assert(!open_model_input(reader, bytes, bytes - 1, budget, reserve, work, live));
    assert(!open_model_input(reader, bytes - 1, bytes, budget, reserve, work, live));
    assert(!open_model_input(writer, bytes, bytes, budget, reserve, work, live));
    assert(!open_model_input(-1, bytes, bytes, budget, reserve, work, live));
    assert(pwrite(writer, "X", 1, 0) == 1);
    assert(!open_model_input(reader, bytes, bytes, budget, reserve, work, live));
    assert(pwrite(writer, "G", 1, 0) == 1);
    assert(lseek(reader, 0, SEEK_CUR) == 0);
    {
        auto input = open_model_input(reader, bytes, bytes, budget, reserve, work, live);
        assert(input && lseek(reader, 0, SEEK_CUR) == 0);
        assert(fgetc(input.get()) == 'G');
    }
    assert(fcntl(reader, F_GETFD) >= 0);
    close(reader);
    close(writer);
    std::puts("PASS GGUF combined input admission and descriptor ownership");
}
